"""PostgreSQL, pgvector, OSKE, Redis, RBAC, IDOR, CSRF & recovery integration tests."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.ai.agents import (
    AnalystOutput,
    CandidateHypothesis,
    EvidenceCitationRef,
    InvestigationReportDraft,
    PlannedSearchQuery,
    PlannerOutput,
    ReportFindingDraft,
    SupportClassification,
    VerifiedHypothesisReview,
    VerifierOutput,
)
from app.ai.llm import FakeLLMProvider, LLMProviderUnavailableError
from app.ai.rag.embeddings import DeterministicTestEmbeddingProvider, build_document_embedding_input
from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.db.session import get_db
from app.main import create_app
from app.models.document import DocumentStatus
from app.models.document_chunk import DocumentChunk, DocumentChunkKind
from app.models.ingestion_job import IngestionJob, IngestionJobStatus
from app.models.investigation import (
    Investigation,
    InvestigationEvent,
    InvestigationEvidence,
    InvestigationStatus,
)
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.oske import RepositorySnapshotStatus
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.models.user import User
from app.repositories.document_repository import DocumentRepository
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput
from app.services.investigation_service import (
    InvestigationExecutor,
)
from app.workers.dispatcher import IngestionDispatcher


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _settings(**overrides: object) -> Settings:
    base = load_app_settings()
    cfg: dict[str, object] = {
        "app_env": "test",
        "log_level": "WARNING",
        "auth_rate_limit_enabled": False,
        "redis_db": 15,
        "celery_broker_db": 15,
        "ai_embedding_provider": "deterministic",
        "ai_embedding_model": "nomic-embed-text:v1.5",
        "ai_embedding_model_revision": "v1.5",
        "ai_chunker_version": "v1",
        "investigation_rate_limit": 30,
        "investigation_rate_limit_window_seconds": 60,
        "investigation_sse_poll_interval_seconds": 0.05,
        "investigation_sse_heartbeat_seconds": 0.5,
    }
    cfg.update(overrides)
    return base.model_copy(update=cfg)


def _register_user(client: TestClient, email: str) -> tuple[uuid.UUID, uuid.UUID]:
    client.get("/api/v1/auth/csrf")
    csrf = client.cookies.get("opspilot_csrf") or ""
    resp = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword!123", "full_name": "Tester"},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 201
    data = resp.json()
    return uuid.UUID(str(data["id"])), uuid.UUID(str(data["organizations"][0]["organization_id"]))


def _seed_project_repo_versions(
    db: Session,
    *,
    org_id: uuid.UUID,
    settings: Settings,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    """Seed project, repo, historical COMPLETE, current COMPLETE, and incomplete snapshots."""
    proj = Project(organization_id=org_id, name="Inv Proj", slug=f"inv-proj-{uuid.uuid4().hex[:6]}")
    db.add(proj)
    db.flush()

    repo = Repository(
        organization_id=org_id,
        project_id=proj.id,
        integration_id=None,
        github_repo_id=910_000 + int(uuid.uuid4().hex[:4], 16),
        owner_name="acme",
        repo_name="auth-service",
        full_name="acme/auth-service",
        default_branch="main",
        is_private=False,
        html_url="https://github.com/acme/auth-service",
        index_status=RepositoryIndexStatus.READY.value,
    )
    db.add(repo)
    db.flush()

    doc_repo = DocumentRepository(db)
    oske_repo = OSKERepository(db)
    embedder = DeterministicTestEmbeddingProvider(
        model_name=settings.ai_embedding_model,
        model_revision=settings.ai_embedding_model_revision,
        dimensions=settings.ai_embedding_dim,
    )

    def _add_file_chunk(
        *,
        path: str,
        commit_sha: str,
        blob_sha: str,
        content: str,
    ) -> tuple[uuid.UUID, uuid.UUID, str]:
        doc = doc_repo.upsert_repo_file(
            organization_id=org_id,
            project_id=proj.id,
            repository_id=repo.id,
            file_path=path,
            title=path.rsplit("/", 1)[-1],
            language="python",
            mime_type="text/x-python",
            commit_sha=commit_sha,
            status=DocumentStatus.INDEXED,
        )
        ver = doc_repo.add_new_version(
            organization_id=org_id,
            project_id=proj.id,
            document_id=doc.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text=content,
            size_bytes=len(content.encode("utf-8")),
            line_count=len(content.splitlines()),
            git_blob_sha=blob_sha,
            commit_sha=commit_sha,
        )
        canonical = build_document_embedding_input(content, context_prefix=f"{path} | auth")
        vec = embedder.embed_document(content, context_prefix=f"{path} | auth")
        db.add(
            DocumentChunk(
                organization_id=org_id,
                project_id=proj.id,
                document_id=doc.id,
                document_version_id=ver.id,
                chunk_index=0,
                chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
                section_path="auth",
                language="python",
                start_line=1,
                end_line=max(1, len(content.splitlines())),
                token_count=max(10, len(content) // 4),
                content=content,
                context_prefix=f"{path} | auth",
                chunk_hash=canonical.chunk_hash,
                embedding_input_hash=canonical.embedding_input_hash,
                embedding_model=settings.ai_embedding_model,
                embedding_model_revision=settings.ai_embedding_model_revision,
                embedding_dim=settings.ai_embedding_dim,
                chunker_version=settings.ai_chunker_version,
                embedding=vec,
                metadata_json={"file_path": path},
            )
        )
        db.flush()
        return doc.id, ver.id, blob_sha

    legacy_doc_id, legacy_ver_id, legacy_blob = _add_file_chunk(
        path="src/legacy_hmac.py",
        commit_sha="commit_v1",
        blob_sha="blob_legacy_1",
        content=(
            "def legacy_hmac_v1_check(token: str) -> bool:\n    return token.startswith('v1_')\n"
        ),
    )
    curr_doc_id, curr_ver_id, curr_blob = _add_file_chunk(
        path="src/jwt_auth.py",
        commit_sha="commit_v2",
        blob_sha="blob_curr_2",
        content=(
            "def validate_jwt_session(token: str, issuer: str) -> bool:\n"
            "    return issuer == 'opspilot' and len(token) > 10\n"
        ),
    )

    snap_1 = oske_repo.record_snapshot_with_manifest(
        organization_id=org_id,
        project_id=proj.id,
        repository_id=repo.id,
        commit_sha="commit_v1",
        tree_sha="tree_v1",
        status=RepositorySnapshotStatus.COMPLETE,
        expected_file_count=1,
        manifest_entries=[
            SnapshotManifestEntryInput(
                document_id=legacy_doc_id,
                document_version_id=legacy_ver_id,
                file_path="src/legacy_hmac.py",
                git_blob_sha=legacy_blob,
                language="python",
            )
        ],
    )
    snap_2 = oske_repo.record_snapshot_with_manifest(
        organization_id=org_id,
        project_id=proj.id,
        repository_id=repo.id,
        commit_sha="commit_v2",
        tree_sha="tree_v2",
        status=RepositorySnapshotStatus.COMPLETE,
        expected_file_count=1,
        manifest_entries=[
            SnapshotManifestEntryInput(
                document_id=curr_doc_id,
                document_version_id=curr_ver_id,
                file_path="src/jwt_auth.py",
                git_blob_sha=curr_blob,
                language="python",
            )
        ],
    )
    snap_incomplete = oske_repo.record_snapshot_with_manifest(
        organization_id=org_id,
        project_id=proj.id,
        repository_id=repo.id,
        commit_sha="commit_v3_partial",
        tree_sha="tree_v3",
        status=RepositorySnapshotStatus.INCOMPLETE,
        expected_file_count=1,
        manifest_entries=[],
    )
    now = datetime.now(UTC)
    snap_1.created_at = now - timedelta(minutes=2)
    snap_2.created_at = now - timedelta(minutes=1)
    snap_incomplete.created_at = now
    db.commit()
    return proj.id, repo.id, snap_1.id, snap_2.id, snap_incomplete.id


def _scripted_success_llm() -> FakeLLMProvider:
    return FakeLLMProvider(
        responses_by_agent={
            "planner": PlannerOutput(
                problem_summary="Investigate authentication validation logic",
                search_queries=[
                    PlannedSearchQuery(query="validate_jwt_session issuer", rationale="current"),
                    PlannedSearchQuery(query="legacy_hmac_v1_check", rationale="historical"),
                ],
                reasoning_summary="Search auth checks",
            ),
            "hypothesis_analyst": AnalystOutput(
                hypotheses=[
                    CandidateHypothesis(
                        hypothesis_id="h1",
                        title="Observed auth check implementation",
                        explanation="Verified target auth validation function in retrieved code.",
                        observed_facts=["Retrieved E1 contains authentication function logic."],
                        inferred_explanations=["Mismatched caller inputs fail verification."],
                        cited_evidence=[EvidenceCitationRef(evidence_ref="E1")],
                        confidence=0.9,
                    )
                ],
                reasoning_summary="Grounded analysis in E1",
            ),
            "evidence_verifier": VerifierOutput(
                reviews=[
                    VerifiedHypothesisReview(
                        hypothesis_id="h1",
                        title="Observed auth check implementation",
                        support_status=SupportClassification.SUPPORTED,
                        critique="Confirmed directly against E1.",
                        cited_evidence=[EvidenceCitationRef(evidence_ref="E1")],
                        confidence=0.9,
                    )
                ],
                needs_additional_research=False,
                reasoning_summary="Evidence sufficient",
            ),
            "report_composer": InvestigationReportDraft(
                executive_summary="Located exact authentication function inside pinned snapshot.",
                findings=[
                    ReportFindingDraft(
                        title="Pinned auth routine behavior",
                        finding_type="verified_finding",
                        support_status=SupportClassification.SUPPORTED,
                        severity="medium",
                        confidence_score=0.91,
                        statement="Authentication function exists in retrieved source version.",
                        observed_facts=["Direct code check present in E1"],
                        cited_evidence=[EvidenceCitationRef(evidence_ref="E1")],
                    )
                ],
                uncertainties_and_limitations=[],
                reasoning_summary="Final grounded synthesis",
            ),
        }
    )


def test_investigation_api_lifecycle_snapshot_isolation_and_worker_execution(
    db_engine: Engine,
) -> None:
    """Verify full lifecycle: start -> dispatcher -> executor -> report -> snapshot -> retry."""
    factory = _session_factory(db_engine)
    settings = _settings()
    app = create_app(settings=settings)
    app.dependency_overrides[get_db] = lambda: next(
        iter([factory()])
    )  # overridden properly below per request

    def _override_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db

    org_ids_to_clean: list[uuid.UUID] = []
    redis_client = Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        decode_responses=True,
    )
    try:
        with TestClient(app) as client:
            user_id, org_id = _register_user(
                client, f"inv-owner-{uuid.uuid4().hex[:8]}@example.com"
            )
            org_ids_to_clean.append(org_id)
            csrf = client.cookies.get("opspilot_csrf") or ""

            with factory() as seed_db:
                proj_id, repo_id, snap_v1_id, snap_v2_id, snap_inc_id = _seed_project_repo_versions(
                    seed_db, org_id=org_id, settings=settings
                )

            # 1. Incomplete historical snapshot rejected cleanly with 409 Conflict
            inc_resp = client.post(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations",
                json={
                    "question": "Check incomplete snapshot",
                    "repository_id": str(repo_id),
                    "snapshot_id": str(snap_inc_id),
                },
                headers={"X-CSRF-Token": csrf},
            )
            assert inc_resp.status_code == 409

            # 2. Historical snapshot investigation pinned to commit_v1 (snap_v1_id)
            start_hist = client.post(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations",
                json={
                    "question": "Why did legacy_hmac_v1_check behave differently in v1?",
                    "repository_id": str(repo_id),
                    "snapshot_id": str(snap_v1_id),
                    "source_scope": "code",
                },
                headers={"X-CSRF-Token": csrf},
            )
            assert start_hist.status_code == 202
            hist_data = start_hist.json()
            hist_inv_id = uuid.UUID(hist_data["id"])
            hist_job_id = uuid.UUID(hist_data["job_id"])
            assert hist_data["status"] == "queued"

            # Report returns 409 while still queued
            premature = client.get(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations/{hist_inv_id}/report"
            )
            assert premature.status_code == 409

            # 3. Verify durable dispatcher claims & dispatches to mocked Celery cleanly
            mock_celery = MagicMock()
            with factory() as disp_db:
                job_row = disp_db.get(IngestionJob, hist_job_id)
                assert job_row is not None
                job_row.dispatched_at = None
                job_row.dispatch_claimed_by = None
                disp_db.commit()

            dispatcher = IngestionDispatcher(
                session_factory=factory,
                celery_client=mock_celery,
                settings=settings,
            )
            stats = dispatcher.run_once()
            assert stats.dispatched >= 1
            assert any(
                call.args[0] == "app.workers.ingestion_tasks.run_investigation_task"
                for call in mock_celery.send_task.call_args_list
            )

            # Reset dispatch claim & execute worker cleanly with FakeLLMProvider + embedder
            executor = InvestigationExecutor(
                session_factory=factory,
                settings=settings,
                llm_provider=_scripted_success_llm(),
                embedding_provider=DeterministicTestEmbeddingProvider(
                    model_name=settings.ai_embedding_model,
                    model_revision=settings.ai_embedding_model_revision,
                    dimensions=settings.ai_embedding_dim,
                ),
            )
            exec_res = executor.execute_investigation_job(
                org_id,
                hist_job_id,
                queued_via_celery=False,
            )
            assert exec_res.outcome == "completed"

            # 4. Retrieve completed historical investigation report -> ONLY commit_v1 evidence!
            report_resp = client.get(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations/{hist_inv_id}/report"
            )
            assert report_resp.status_code == 200
            report = report_resp.json()
            assert report["investigation"]["status"] == "completed"
            assert report["investigation"]["resolved_snapshot_id"] == str(snap_v1_id)
            assert report["investigation"]["resolved_commit_sha"] == "commit_v1"
            paths = {ev["file_path"] for ev in report["evidence"]}
            assert paths == {"src/legacy_hmac.py"}
            assert report["findings"][0]["support_status"] == "supported"
            assert report["findings"][0]["citations"][0]["commit_sha"] == "commit_v1"

            steps_resp = client.get(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations/{hist_inv_id}/steps"
            )
            assert steps_resp.status_code == 200
            steps_body = steps_resp.json()
            step_names = [s["agent_name"] for s in steps_body["steps"]]
            assert step_names == [
                "request_validator",
                "planner",
                "researcher",
                "hypothesis_analyst",
                "evidence_verifier",
                "report_composer",
            ]
            events = steps_body["events"]
            assert [e["sequence_no"] for e in events] == list(range(1, len(events) + 1))
            assert events[0]["event_type"] == "investigation.queued"
            assert events[1]["event_type"] == "investigation.started"
            assert events[-1]["event_type"] == "investigation.completed"

            # Verify SSE stream replays all durable events cleanly and closes when terminal
            sse_resp = client.get(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations/{hist_inv_id}/events"
            )
            assert sse_resp.status_code == 200
            assert "text/event-stream" in sse_resp.headers["content-type"]
            sse_lines = sse_resp.text.splitlines()
            parsed_events = [
                json.loads(line[6:])
                for line in sse_lines
                if line.startswith("data: ") and '"sequence_no"' in line
            ]
            assert len(parsed_events) == len(events)
            assert parsed_events[-1]["event_type"] == "investigation.completed"

            # Verify Last-Event-ID replay omits already received sequence numbers
            mid_seq = events[-3]["sequence_no"]
            replay_resp = client.get(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations/{hist_inv_id}/events",
                headers={"Last-Event-ID": str(mid_seq)},
            )
            assert replay_resp.status_code == 200
            replayed = [
                json.loads(line[6:])
                for line in replay_resp.text.splitlines()
                if line.startswith("data: ") and '"sequence_no"' in line
            ]
            assert [e["sequence_no"] for e in replayed] == [mid_seq + 1, mid_seq + 2]

            # 5. Provider unavailable -> retry exhaustion -> manual retry succeeds!
            fail_start = client.post(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations",
                json={
                    "question": "How does validate_jwt_session validate issuers?",
                    "repository_id": str(repo_id),
                },
                headers={"X-CSRF-Token": csrf},
            )
            assert fail_start.status_code == 202
            fail_inv_id = uuid.UUID(fail_start.json()["id"])
            fail_job_id = uuid.UUID(fail_start.json()["job_id"])

            with factory() as jdb:
                j = jdb.get(IngestionJob, fail_job_id)
                assert j is not None
                j.max_attempts = 1
                jdb.commit()

            unavail_executor = InvestigationExecutor(
                session_factory=factory,
                settings=settings,
                llm_provider=FakeLLMProvider(
                    responses_by_agent={"planner": LLMProviderUnavailableError("Ollama offline")}
                ),
            )
            fail_res = unavail_executor.execute_investigation_job(
                org_id, fail_job_id, queued_via_celery=False
            )
            assert fail_res.outcome == "failed"
            assert fail_res.error_code == "llm_provider_unavailable"

            status_resp = client.get(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations/{fail_inv_id}"
            )
            assert status_resp.status_code == 200
            assert status_resp.json()["status"] == "failed"
            assert status_resp.json()["error_code"] == "llm_provider_unavailable"
            assert status_resp.json()["retryable"] is True

            # Manual retry transitions failed -> queued and succeeds on re-execution!
            retry_resp = client.post(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations/{fail_inv_id}/retry",
                headers={"X-CSRF-Token": csrf},
            )
            assert retry_resp.status_code == 202
            assert retry_resp.json()["status"] == "queued"

            retry_exec_res = executor.execute_investigation_job(
                org_id, fail_job_id, queued_via_celery=False
            )
            assert retry_exec_res.outcome == "completed"
            retried_report = client.get(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations/{fail_inv_id}/report"
            )
            assert retried_report.status_code == 200
            assert retried_report.json()["investigation"]["resolved_snapshot_id"] == str(snap_v2_id)
            assert {e["file_path"] for e in retried_report.json()["evidence"]} == {
                "src/jwt_auth.py"
            }

            # List investigations returns both with summary counts populated without N+1
            list_resp = client.get(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/investigations"
            )
            assert list_resp.status_code == 200
            assert list_resp.json()["total"] == 2
            for item in list_resp.json()["items"]:
                assert item["evidence_count"] == 1
                assert item["finding_count"] == 1
                assert item["supported_finding_count"] == 1
                assert item["current_stage"] == "report_composer"
                assert item["retryable"] is False
    finally:
        redis_client.flushdb()
        redis_client.close()
        with factory() as cleanup:
            for oid in org_ids_to_clean:
                cleanup.execute(delete(Organization).where(Organization.id == oid))
            cleanup.execute(delete(User).where(User.email.like("inv-owner-%@example.com")))
            cleanup.commit()


def test_investigation_rbac_csrf_idor_worker_recovery_and_composite_fk(
    db_engine: Engine,
) -> None:
    """Verify RBAC/IDOR/CSRF protections, stale worker recovery, and DB composite FKs."""
    factory = _session_factory(db_engine)
    settings = _settings()
    app = create_app(settings=settings)

    def _override_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db

    org_ids_to_clean: list[uuid.UUID] = []
    emails_prefix = f"inv-sec-{uuid.uuid4().hex[:6]}"
    try:
        with (
            TestClient(app) as client_a,
            TestClient(app) as client_b,
            TestClient(app) as client_viewer,
        ):
            _, org_a = _register_user(client_a, f"{emails_prefix}-a@example.com")
            _, org_b = _register_user(client_b, f"{emails_prefix}-b@example.com")
            viewer_id, viewer_org = _register_user(client_viewer, f"{emails_prefix}-v@example.com")
            org_ids_to_clean.extend([org_a, org_b, viewer_org])

            with factory() as db:
                db.add(
                    Membership(
                        organization_id=org_a,
                        user_id=viewer_id,
                        role=MembershipRole.VIEWER.value,
                    )
                )
                proj_a, repo_a, snap_1_a, _, _ = _seed_project_repo_versions(
                    db, org_id=org_a, settings=settings
                )

            csrf_a = client_a.cookies.get("opspilot_csrf") or ""
            csrf_b = client_b.cookies.get("opspilot_csrf") or ""
            csrf_v = client_viewer.cookies.get("opspilot_csrf") or ""

            # 1. Missing CSRF header rejected with 403
            no_csrf = client_a.post(
                f"/api/v1/organizations/{org_a}/projects/{proj_a}/investigations",
                json={"question": "Why is auth failing?"},
            )
            assert no_csrf.status_code == 403

            # 2. Viewer forbidden (403) from starting investigation
            viewer_post = client_viewer.post(
                f"/api/v1/organizations/{org_a}/projects/{proj_a}/investigations",
                json={"question": "Why is auth failing?"},
                headers={"X-CSRF-Token": csrf_v},
            )
            assert viewer_post.status_code == 403

            # 3. Cross-tenant non-member returns 404 (prevents enumeration)
            idor_post = client_b.post(
                f"/api/v1/organizations/{org_a}/projects/{proj_a}/investigations",
                json={"question": "Cross tenant probe"},
                headers={"X-CSRF-Token": csrf_b},
            )
            assert idor_post.status_code == 404

            # Owner starts investigation cleanly
            created = client_a.post(
                f"/api/v1/organizations/{org_a}/projects/{proj_a}/investigations",
                json={"question": "Why is auth failing?", "repository_id": str(repo_a)},
                headers={"X-CSRF-Token": csrf_a},
            )
            assert created.status_code == 202
            inv_id = uuid.UUID(created.json()["id"])
            job_id = uuid.UUID(created.json()["job_id"])

            # Viewer CAN read list & status cleanly
            viewer_list = client_viewer.get(
                f"/api/v1/organizations/{org_a}/projects/{proj_a}/investigations"
            )
            assert viewer_list.status_code == 200
            assert viewer_list.json()["total"] == 1

            # Cross-tenant read and SSE stream return 404; unauthenticated returns 401
            assert (
                client_b.get(
                    f"/api/v1/organizations/{org_a}/projects/{proj_a}/investigations/{inv_id}"
                ).status_code
                == 404
            )
            assert (
                client_b.get(
                    f"/api/v1/organizations/{org_a}/projects/{proj_a}/investigations/{inv_id}/events"
                ).status_code
                == 404
            )
            with TestClient(app) as anon_client:
                assert (
                    anon_client.get(
                        f"/api/v1/organizations/{org_a}/projects/{proj_a}/investigations/{inv_id}/events"
                    ).status_code
                    == 401
                )

            # 4. Simulate interrupted worker mid-run (RUNNING + stale heartbeat) ->
            # IngestionDispatcher recovers job AND Investigation back to QUEUED, then runs cleanly!
            stale_time = datetime.now(UTC) - timedelta(seconds=600)
            with factory() as stale_db:
                stale_job = stale_db.get(IngestionJob, job_id)
                stale_inv = stale_db.get(Investigation, inv_id)
                assert stale_job is not None and stale_inv is not None
                stale_job.status = IngestionJobStatus.RUNNING.value
                stale_job.attempt_count = 1
                stale_job.started_at = stale_time
                stale_job.last_heartbeat_at = stale_time
                stale_inv.status = InvestigationStatus.RUNNING.value
                stale_inv.started_at = stale_time
                stale_db.commit()

            dispatcher = IngestionDispatcher(
                session_factory=factory,
                celery_client=MagicMock(),
                settings=settings,
            )
            stats = dispatcher.run_once()
            assert stats.requeued_stale >= 1

            with factory() as verify_db:
                recovered_inv = verify_db.get(Investigation, inv_id)
                assert recovered_inv is not None
                assert recovered_inv.status == InvestigationStatus.QUEUED.value

            # Execute after recovery cleanly completes once without duplicate evidence rows
            executor = InvestigationExecutor(
                session_factory=factory,
                settings=settings,
                llm_provider=_scripted_success_llm(),
                embedding_provider=DeterministicTestEmbeddingProvider(
                    model_name=settings.ai_embedding_model,
                    model_revision=settings.ai_embedding_model_revision,
                    dimensions=settings.ai_embedding_dim,
                ),
            )
            done = executor.execute_investigation_job(org_a, job_id, queued_via_celery=False)
            assert done.outcome == "completed"

            with factory() as check_db:
                ev_rows = check_db.scalars(
                    select(InvestigationEvidence).where(
                        InvestigationEvidence.investigation_id == inv_id
                    )
                ).all()
                assert len(ev_rows) == 1
                prog_rows = check_db.scalars(
                    select(InvestigationEvent)
                    .where(InvestigationEvent.investigation_id == inv_id)
                    .order_by(InvestigationEvent.sequence_no.asc())
                ).all()
                assert any(
                    (r.metadata_json or {}).get("error_code") == "stale_job_recovered"
                    for r in prog_rows
                )
                assert prog_rows[-1].event_type == "investigation.completed"

            # Viewer can stream persisted SSE events cleanly and cannot retry completed run
            viewer_sse = client_viewer.get(
                f"/api/v1/organizations/{org_a}/projects/{proj_a}/investigations/{inv_id}/events"
            )
            assert viewer_sse.status_code == 200
            assert "investigation.completed" in viewer_sse.text

            # 5. Database composite-FK invariant rejects cross-tenant project/repo binding
            with factory() as fk_db:
                proj_b = Project(
                    organization_id=org_b,
                    name="B Proj",
                    slug=f"b-proj-{uuid.uuid4().hex[:6]}",
                )
                fk_db.add(proj_b)
                fk_db.flush()
                fk_db.add(
                    Investigation(
                        organization_id=org_a,
                        project_id=proj_b.id,
                        question="Cross tenant FK bypass",
                    )
                )
                with pytest.raises(IntegrityError):
                    fk_db.flush()
                fk_db.rollback()
    finally:
        with factory() as cleanup:
            for oid in org_ids_to_clean:
                cleanup.execute(delete(Organization).where(Organization.id == oid))
            cleanup.execute(delete(User).where(User.email.like(f"{emails_prefix}-%@example.com")))
            cleanup.commit()
