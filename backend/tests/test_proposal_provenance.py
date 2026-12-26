"""Task 13 Milestone 1 regression tests for investigation-to-proposal provenance & PR bodies."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.db.session import get_db
from app.main import create_app
from app.models.approval import (
    ActionProposal,
    ProposalActionType,
    ProposalStatus,
)
from app.models.document import Document, DocumentSourceType, DocumentStatus, DocumentVersion
from app.models.execution import ExecutionStage
from app.models.investigation import (
    Investigation,
    InvestigationEvidence,
    InvestigationFinding,
    InvestigationStatus,
)
from app.models.membership import MembershipRole
from app.models.organization import Organization
from app.models.oske import RepositorySnapshotStatus
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.models.user import User
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput
from app.schemas.approval import ProposedFileOperation
from app.services.action_executor import ActionExecutor, _ExecutionPlan
from app.services.project_service import ProjectService
from app.services.proposal_integrity import verify_proposal_payload_integrity

_TRACKED_ORGS: set[uuid.UUID] = set()
_TRACKED_USERS: set[uuid.UUID] = set()


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _test_settings() -> Settings:
    base = load_app_settings()
    return base.model_copy(
        update={
            "app_env": "test",
            "log_level": "WARNING",
            "auth_rate_limit_enabled": False,
            "redis_db": 15,
            "celery_broker_db": 15,
            "ai_embedding_provider": "deterministic",
            "approval_rate_limit": 60,
            "approval_rate_limit_window_seconds": 60,
        }
    )


def _make_client(engine: Engine, settings: Settings) -> TestClient:
    app = create_app(settings=settings)
    factory = _session_factory(engine)

    def _override_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[load_app_settings] = lambda: settings
    return TestClient(app)


@pytest.fixture(autouse=True)
def _cleanup_committed_rows(db_engine: Engine):
    yield
    with _session_factory(db_engine)() as cleanup_db:
        if _TRACKED_ORGS:
            cleanup_db.execute(delete(Organization).where(Organization.id.in_(list(_TRACKED_ORGS))))
            _TRACKED_ORGS.clear()
        if _TRACKED_USERS:
            cleanup_db.execute(delete(User).where(User.id.in_(list(_TRACKED_USERS))))
            _TRACKED_USERS.clear()
        cleanup_db.commit()


def _csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.cookies.get("opspilot_csrf")
    if not token:
        token = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    return {"X-CSRF-Token": token}


def _register_user(client: TestClient, *, email: str, full_name: str) -> dict[str, object]:
    csrf_token = _csrf_headers(client)["X-CSRF-Token"]
    resp = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword!123", "full_name": full_name},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    _TRACKED_USERS.add(uuid.UUID(data["id"]))
    for entry in data.get("organizations", []):
        _TRACKED_ORGS.add(uuid.UUID(entry["organization_id"]))
    return data


def _add_member(
    owner_client: TestClient,
    *,
    org_id: uuid.UUID,
    email: str,
    role: str,
) -> None:
    resp = owner_client.post(
        f"/api/v1/organizations/{org_id}/members",
        json={"email": email, "role": role},
        headers=_csrf_headers(owner_client),
    )
    assert resp.status_code == 201, resp.text


def _seed_repo_with_snapshot(
    db: Session,
    *,
    org_id: uuid.UUID,
    proj_id: uuid.UUID,
    owner_id: uuid.UUID,
    repo_name: str,
    file_path: str = "main.py",
    commit_sha: str = "0" * 40,
    blob_sha: str = "1" * 40,
    tree_sha: str = "2" * 40,
) -> dict[str, uuid.UUID | str]:
    repo = Repository(
        organization_id=org_id,
        project_id=proj_id,
        connected_by_user_id=owner_id,
        github_repo_id=abs(hash(f"{proj_id}:{repo_name}")) % 1_000_000_000 + 10_000,
        owner_name="acme",
        repo_name=repo_name,
        full_name=f"acme/{repo_name}",
        default_branch="main",
        is_private=True,
        html_url=f"https://github.com/acme/{repo_name}",
        index_status=RepositoryIndexStatus.READY.value,
    )
    db.add(repo)
    db.flush()

    doc = Document(
        organization_id=org_id,
        project_id=proj_id,
        repository_id=repo.id,
        source_type=DocumentSourceType.REPO_FILE.value,
        title=file_path,
        file_path=file_path,
        mime_type="text/x-python",
        language="python",
        status=DocumentStatus.INDEXED.value,
    )
    db.add(doc)
    db.flush()

    ver = DocumentVersion(
        organization_id=org_id,
        project_id=proj_id,
        document_id=doc.id,
        version_number=1,
        content_hash="3" * 64,
        git_blob_sha=blob_sha,
        commit_sha=commit_sha,
        content_text=(
            "def calculate_retry_delay(attempt: int) -> int:\n    return 2 * (2 ** attempt)\n"
        ),
        size_bytes=75,
        line_count=2,
        is_current=True,
    )
    db.add(ver)
    db.flush()

    snap = OSKERepository(db).record_snapshot_with_manifest(
        organization_id=org_id,
        project_id=proj_id,
        repository_id=repo.id,
        branch_name="main",
        commit_sha=commit_sha,
        tree_sha=tree_sha,
        status=RepositorySnapshotStatus.COMPLETE,
        expected_file_count=1,
        manifest_entries=[
            SnapshotManifestEntryInput(
                document_id=doc.id,
                document_version_id=ver.id,
                file_path=file_path,
                git_blob_sha=blob_sha,
                language="python",
            )
        ],
    )
    return {
        "repo_id": repo.id,
        "doc_id": doc.id,
        "version_id": ver.id,
        "snapshot_id": snap.id,
        "commit_sha": commit_sha,
        "blob_sha": blob_sha,
    }


def _seed_uploaded_doc(
    db: Session,
    *,
    org_id: uuid.UUID,
    proj_id: uuid.UUID,
    owner_id: uuid.UUID,
    file_path: str = "docs/retry-policy.md",
) -> tuple[uuid.UUID, uuid.UUID]:
    doc = Document(
        organization_id=org_id,
        project_id=proj_id,
        repository_id=None,
        source_type=DocumentSourceType.UPLOADED_DOC.value,
        title=file_path,
        file_path=file_path,
        mime_type="text/markdown",
        language="markdown",
        raw_file_sha256="4" * 64,
        status=DocumentStatus.INDEXED.value,
        created_by_user_id=owner_id,
    )
    db.add(doc)
    db.flush()
    ver = DocumentVersion(
        organization_id=org_id,
        project_id=proj_id,
        document_id=doc.id,
        version_number=1,
        content_hash="5" * 64,
        content_text="# Retry Policy\nMaximum delay is 30 seconds.\n",
        size_bytes=42,
        line_count=2,
        is_current=True,
    )
    db.add(ver)
    db.flush()
    return doc.id, ver.id


def _create_investigation(
    db: Session,
    *,
    org_id: uuid.UUID,
    proj_id: uuid.UUID,
    owner_id: uuid.UUID,
    status: InvestigationStatus,
    question: str,
    repo_id: uuid.UUID | None = None,
    snapshot_id: uuid.UUID | None = None,
    commit_sha: str | None = None,
) -> Investigation:
    inv = Investigation(
        organization_id=org_id,
        project_id=proj_id,
        repository_id=repo_id,
        snapshot_id=snapshot_id,
        resolved_snapshot_id=snapshot_id,
        resolved_commit_sha=commit_sha,
        created_by_user_id=owner_id,
        question=question,
        status=status.value,
    )
    db.add(inv)
    db.flush()
    return inv


def test_investigation_lifecycle_status_filtering_and_snapshot_guards(db_engine: Engine) -> None:
    """Verify completed/partial accepted, active/failed rejected, cross-repo/snapshot blocked."""
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)
    member_client = _make_client(engine=db_engine, settings=settings)
    other_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, member_client, other_client:
        owner_reg = _register_user(
            owner_client, email=f"owner-prov-{suffix}@example.com", full_name="Owner"
        )
        member_reg = _register_user(
            member_client, email=f"member-prov-{suffix}@example.com", full_name="Member"
        )
        other_reg = _register_user(
            other_client, email=f"other-prov-{suffix}@example.com", full_name="Other"
        )
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        other_org_id = uuid.UUID(other_reg["organizations"][0]["organization_id"])
        other_id = uuid.UUID(other_reg["id"])
        _add_member(
            owner_client,
            org_id=org_id,
            email=str(member_reg["email"]),
            role=MembershipRole.MEMBER.value,
        )

        factory = _session_factory(db_engine)
        with factory() as db:
            proj_a = Project(organization_id=org_id, name=f"ProjA-{suffix}", slug=f"pa-{suffix}")
            proj_b = Project(organization_id=org_id, name=f"ProjB-{suffix}", slug=f"pb-{suffix}")
            proj_other = Project(
                organization_id=other_org_id, name=f"ProjO-{suffix}", slug=f"po-{suffix}"
            )
            db.add_all([proj_a, proj_b, proj_other])
            db.flush()

            repo_a = _seed_repo_with_snapshot(
                db,
                org_id=org_id,
                proj_id=proj_a.id,
                owner_id=owner_id,
                repo_name=f"repo-a-{suffix}",
                commit_sha="a" * 40,
                blob_sha="b" * 40,
            )
            repo_a2 = _seed_repo_with_snapshot(
                db,
                org_id=org_id,
                proj_id=proj_a.id,
                owner_id=owner_id,
                repo_name=f"repo-a2-{suffix}",
                file_path="other.py",
                commit_sha="c" * 40,
                blob_sha="d" * 40,
            )
            repo_b = _seed_repo_with_snapshot(
                db,
                org_id=org_id,
                proj_id=proj_b.id,
                owner_id=owner_id,
                repo_name=f"repo-b-{suffix}",
                commit_sha="e" * 40,
                blob_sha="f" * 40,
            )
            repo_other = _seed_repo_with_snapshot(
                db,
                org_id=other_org_id,
                proj_id=proj_other.id,
                owner_id=other_id,
                repo_name=f"repo-o-{suffix}",
                commit_sha="7" * 40,
                blob_sha="8" * 40,
            )
            up_doc_id, up_ver_id = _seed_uploaded_doc(
                db, org_id=org_id, proj_id=proj_a.id, owner_id=owner_id
            )

            # Non-terminal / failed investigations (must be rejected)
            bad_invs: dict[str, uuid.UUID] = {}
            for st in (
                InvestigationStatus.QUEUED,
                InvestigationStatus.RUNNING,
                InvestigationStatus.FAILED,
                InvestigationStatus.CANCELLED,
            ):
                bad = _create_investigation(
                    db,
                    org_id=org_id,
                    proj_id=proj_a.id,
                    owner_id=owner_id,
                    status=st,
                    question=f"Bad {st.value}",
                    repo_id=repo_a["repo_id"],  # type: ignore[arg-type]
                    snapshot_id=repo_a["snapshot_id"],  # type: ignore[arg-type]
                    commit_sha="a" * 40,
                )
                bad_invs[st.value] = bad.id

            # Partial investigation -> must be accepted!
            inv_partial = _create_investigation(
                db,
                org_id=org_id,
                proj_id=proj_a.id,
                owner_id=owner_id,
                status=InvestigationStatus.PARTIAL,
                question="Partial retry delay trace",
                repo_id=repo_a["repo_id"],  # type: ignore[arg-type]
                snapshot_id=repo_a["snapshot_id"],  # type: ignore[arg-type]
                commit_sha="a" * 40,
            )

            # Project-wide COMPLETED investigation with mixed evidence (repo_a, repo_a2, docs)
            inv_proj_wide = _create_investigation(
                db,
                org_id=org_id,
                proj_id=proj_a.id,
                owner_id=owner_id,
                status=InvestigationStatus.COMPLETED,
                question="Project-wide investigation across multiple repos",
                repo_id=None,
                snapshot_id=None,
                commit_sha="a" * 40,
            )
            ev_repo_a = InvestigationEvidence(
                organization_id=org_id,
                project_id=proj_a.id,
                investigation_id=inv_proj_wide.id,
                evidence_ref="E1",
                document_id=repo_a["doc_id"],
                document_version_id=repo_a["version_id"],
                repository_id=repo_a["repo_id"],
                repository_snapshot_id=repo_a["snapshot_id"],
                file_path="main.py",
                source_type=DocumentSourceType.REPO_FILE.value,
                language="python",
                start_line=5,
                end_line=11,
                commit_sha="a" * 40,
                git_blob_sha="b" * 40,
                excerpt="return BASE_DELAY_SECONDS * (2 ** attempt)",
            )
            ev_repo_a2 = InvestigationEvidence(
                organization_id=org_id,
                project_id=proj_a.id,
                investigation_id=inv_proj_wide.id,
                evidence_ref="E2",
                document_id=repo_a2["doc_id"],
                document_version_id=repo_a2["version_id"],
                repository_id=repo_a2["repo_id"],
                repository_snapshot_id=repo_a2["snapshot_id"],
                file_path="other.py",
                source_type=DocumentSourceType.REPO_FILE.value,
                language="python",
                start_line=1,
                end_line=2,
                commit_sha="c" * 40,
                git_blob_sha="d" * 40,
                excerpt="other repo code",
            )
            ev_uploaded = InvestigationEvidence(
                organization_id=org_id,
                project_id=proj_a.id,
                investigation_id=inv_proj_wide.id,
                evidence_ref="E3",
                document_id=up_doc_id,
                document_version_id=up_ver_id,
                repository_id=None,
                repository_snapshot_id=None,
                file_path="docs/retry-policy.md",
                source_type=DocumentSourceType.UPLOADED_DOC.value,
                language="markdown",
                start_line=1,
                end_line=2,
                commit_sha=None,
                git_blob_sha=None,
                excerpt="Maximum delay is 30 seconds.",
            )
            finding_1 = InvestigationFinding(
                organization_id=org_id,
                project_id=proj_a.id,
                investigation_id=inv_proj_wide.id,
                finding_order=0,
                title="Missing maximum retry cap",
                finding_type="verified_finding",
                support_status="supported",
                severity="high",
                confidence_score=0.95,
                statement="Delay formula omits MAX_RETRY_DELAY_SECONDS.",
                citations_json=[{"evidence_ref": "E1", "file_path": "main.py"}],
            )
            finding_2 = InvestigationFinding(
                organization_id=org_id,
                project_id=proj_a.id,
                investigation_id=inv_proj_wide.id,
                finding_order=1,
                title="Recommend min() clamp",
                finding_type="inference",
                support_status="supported",
                severity="medium",
                confidence_score=0.90,
                statement="Wrap return expression in min(..., MAX_RETRY_DELAY_SECONDS).",
                citations_json=[{"evidence_ref": "E3", "file_path": "docs/retry-policy.md"}],
            )
            db.add_all([ev_repo_a, ev_repo_a2, ev_uploaded, finding_1, finding_2])

            inv_proj_b = _create_investigation(
                db,
                org_id=org_id,
                proj_id=proj_b.id,
                owner_id=owner_id,
                status=InvestigationStatus.COMPLETED,
                question="Other project investigation",
                repo_id=repo_b["repo_id"],  # type: ignore[arg-type]
                snapshot_id=repo_b["snapshot_id"],  # type: ignore[arg-type]
            )
            inv_other_org = _create_investigation(
                db,
                org_id=other_org_id,
                proj_id=proj_other.id,
                owner_id=other_id,
                status=InvestigationStatus.COMPLETED,
                question="Other org investigation",
                repo_id=repo_other["repo_id"],  # type: ignore[arg-type]
                snapshot_id=repo_other["snapshot_id"],  # type: ignore[arg-type]
            )
            db.commit()

        url_a = f"/api/v1/organizations/{org_id}/projects/{proj_a.id}/proposals"

        def _base_body(**overrides: object) -> dict[str, object]:
            body: dict[str, object] = {
                "repository_id": str(repo_a["repo_id"]),
                "source_snapshot_id": str(repo_a["snapshot_id"]),
                "action_type": "MODIFY_FILE",
                "title": "Enforce retry cap",
                "description": "Clamp retry delay at 30s.",
                "target_branch": "main",
                "base_commit_sha": "a" * 40,
                "file_operations": [
                    {
                        "path": "main.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": "b" * 40,
                        "proposed_content": (
                            "def calculate_retry_delay(attempt: int) -> int:\n    return 30\n"
                        ),
                    }
                ],
            }
            body.update(overrides)
            return body

        # 1. Queued, running, failed, cancelled investigations MUST be rejected
        for st_val, bad_inv_id in bad_invs.items():
            resp = member_client.post(
                url_a,
                json=_base_body(source_investigation_id=str(bad_inv_id)),
                headers=_csrf_headers(member_client),
            )
            assert resp.status_code == 422, f"Expected 422 for {st_val}, got {resp.text}"

        # 2. Cross-project and cross-org investigations MUST return 404
        for cross_id in (inv_proj_b.id, inv_other_org.id):
            resp = member_client.post(
                url_a,
                json=_base_body(source_investigation_id=str(cross_id)),
                headers=_csrf_headers(member_client),
            )
            assert resp.status_code == 404

        # 3. Fabricated finding_ids, evidence_ids, source_metadata refs MUST be rejected
        for bad_prov in (
            {"finding_ids": [str(uuid.uuid4())]},
            {"evidence_ids": [str(uuid.uuid4())]},
            {
                "file_operations": [
                    {
                        "path": "main.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": "b" * 40,
                        "proposed_content": "def f():\n    return 1\n",
                        "source_metadata": {"finding_ref": str(uuid.uuid4()), "evidence_refs": []},
                    }
                ]
            },
            {
                "file_operations": [
                    {
                        "path": "main.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": "b" * 40,
                        "proposed_content": "def f():\n    return 1\n",
                        "source_metadata": {"evidence_refs": ["E999"]},
                    }
                ]
            },
        ):
            r = member_client.post(
                url_a,
                json=_base_body(source_investigation_id=str(inv_proj_wide.id), **bad_prov),
                headers=_csrf_headers(member_client),
            )
            assert r.status_code in {404, 422}, r.text

        # 4. Cross-repo evidence in project-wide investigation rejected (IDs & source_metadata)
        r_cross_ev_id = member_client.post(
            url_a,
            json=_base_body(
                source_investigation_id=str(inv_proj_wide.id),
                evidence_ids=[str(ev_repo_a2.id)],
            ),
            headers=_csrf_headers(member_client),
        )
        assert r_cross_ev_id.status_code == 422

        r_cross_ev_ref = member_client.post(
            url_a,
            json=_base_body(
                source_investigation_id=str(inv_proj_wide.id),
                file_operations=[
                    {
                        "path": "main.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": "b" * 40,
                        "proposed_content": "def f():\n    return 1\n",
                        "source_metadata": {"evidence_refs": ["E2"]},
                    }
                ],
            ),
            headers=_csrf_headers(member_client),
        )
        assert r_cross_ev_ref.status_code == 422

        # 5. Project-wide investigation with mixed evidence accepts repo_a (E1) + docs (E3)
        r_ok = member_client.post(
            url_a,
            json=_base_body(
                source_investigation_id=str(inv_proj_wide.id),
                finding_ids=[str(finding_1.id)],
                evidence_ids=[str(ev_repo_a.id), str(ev_uploaded.id)],
                file_operations=[
                    {
                        "path": "main.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": "b" * 40,
                        "proposed_content": "def f():\n    return 30\n",
                        "source_metadata": {
                            "summary": "Clamp delay",
                            "finding_ref": str(finding_1.id),
                            "evidence_refs": ["E1", "E3"],
                        },
                    }
                ],
            ),
            headers=_csrf_headers(member_client),
        )
        assert r_ok.status_code == 201, r_ok.text
        created = r_ok.json()
        assert created["source_investigation_id"] == str(inv_proj_wide.id)
        assert created["source_investigation_question"] == inv_proj_wide.question
        assert created["source_investigation_status"] == "completed"
        assert created["linked_findings_count"] == 1
        assert [f["id"] for f in created["linked_findings"]] == [str(finding_1.id)]
        assert created["linked_findings"][0]["title"] == "Missing maximum retry cap"
        assert created["linked_findings"][0]["support_status"] == "supported"
        assert len(created["evidence_references"]) == 2
        # Authoritative DB file_path & start_line/end_line preserved regardless of client
        ev_map = {e["evidence_ref"]: e for e in created["evidence_references"]}
        assert ev_map["E1"]["file_path"] == "main.py"
        assert ev_map["E1"]["start_line"] == 5
        assert ev_map["E1"]["end_line"] == 11
        assert ev_map["E3"]["file_path"] == "docs/retry-policy.md"

        # 6. DRAFT provenance update recalculates payload_sha256; PARTIAL investigation allowed
        patch_finding = member_client.patch(
            f"{url_a}/{created['id']}",
            json={"finding_ids": [str(finding_1.id), str(finding_2.id)]},
            headers=_csrf_headers(member_client),
        )
        assert patch_finding.status_code == 200, patch_finding.text
        patched = patch_finding.json()
        assert patched["payload_sha256"] != created["payload_sha256"]
        assert patched["linked_findings_count"] == 2
        assert len(patched["linked_findings"]) == 2

        # Reject PATCH to failed investigation on draft
        bad_patch = member_client.patch(
            f"{url_a}/{created['id']}",
            json={"source_investigation_id": str(bad_invs["failed"])},
            headers=_csrf_headers(member_client),
        )
        assert bad_patch.status_code == 422

        # Standalone proposal remains supported; PARTIAL investigation also accepted
        r_partial = member_client.post(
            url_a,
            json=_base_body(
                title="From partial investigation",
                source_investigation_id=str(inv_partial.id),
            ),
            headers=_csrf_headers(member_client),
        )
        assert r_partial.status_code == 201, r_partial.text
        assert r_partial.json()["source_investigation_status"] == "partial"

        r_standalone = member_client.post(
            url_a,
            json=_base_body(title="Standalone maintenance proposal"),
            headers=_csrf_headers(member_client),
        )
        assert r_standalone.status_code == 201, r_standalone.text
        assert r_standalone.json()["source_investigation_id"] is None
        assert r_standalone.json()["linked_findings"] == []

        # 7. Submit & approve preserves immutable provenance; derived fields stay off hash
        sub = member_client.post(
            f"{url_a}/{created['id']}/submit",
            json={"ttl_hours": 24},
            headers=_csrf_headers(member_client),
        )
        assert sub.status_code == 200
        submitted_hash = sub.json()["payload_sha256"]

        # Provenance is immutable once submitted/approved; derived fields leave hash intact
        locked_patch = member_client.patch(
            f"{url_a}/{created['id']}",
            json={"source_investigation_id": str(inv_partial.id)},
            headers=_csrf_headers(member_client),
        )
        assert locked_patch.status_code == 409

        app_resp = owner_client.post(
            f"{url_a}/{created['id']}/approve",
            json={"expected_payload_sha256": submitted_hash},
            headers=_csrf_headers(owner_client),
        )
        assert app_resp.status_code == 200
        assert app_resp.json()["status"] == ProposalStatus.APPROVED.value
        assert app_resp.json()["payload_sha256"] == submitted_hash
        assert app_resp.json()["source_investigation_question"] == inv_proj_wide.question

        # 8. Proposal filtering by source_investigation_id (org-level and project-level)
        org_filtered = owner_client.get(
            f"/api/v1/organizations/{org_id}/proposals",
            params={"source_investigation_id": str(inv_proj_wide.id)},
        )
        assert org_filtered.status_code == 200
        org_items = org_filtered.json()["items"]
        assert [item["id"] for item in org_items] == [created["id"]]
        assert org_items[0]["linked_findings_count"] == 2

        proj_filtered = owner_client.get(
            url_a,
            params={"source_investigation_id": str(inv_partial.id)},
        )
        assert proj_filtered.status_code == 200
        assert [item["id"] for item in proj_filtered.json()["items"]] == [r_partial.json()["id"]]

        # Cross-org investigation filter returns empty (never leaks cross-tenant proposals)
        cross_filtered = owner_client.get(
            f"/api/v1/organizations/{org_id}/proposals",
            params={"source_investigation_id": str(inv_other_org.id)},
        )
        assert cross_filtered.status_code == 200
        assert cross_filtered.json()["items"] == []


def test_investigation_deletion_blocked_when_referenced_and_project_cascade_works(
    db_engine: Engine,
) -> None:
    """Direct deletion of a referenced investigation fails; unreferenced & project delete work."""
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)

    with owner_client:
        owner_reg = _register_user(
            owner_client, email=f"owner-del-{suffix}@example.com", full_name="Owner"
        )
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        factory = _session_factory(db_engine)

        with factory() as db:
            proj = Project(organization_id=org_id, name=f"ProjDel-{suffix}", slug=f"pd-{suffix}")
            db.add(proj)
            db.flush()
            repo = _seed_repo_with_snapshot(
                db,
                org_id=org_id,
                proj_id=proj.id,
                owner_id=owner_id,
                repo_name=f"repo-del-{suffix}",
                commit_sha="1" * 40,
                blob_sha="2" * 40,
            )
            inv_ref = _create_investigation(
                db,
                org_id=org_id,
                proj_id=proj.id,
                owner_id=owner_id,
                status=InvestigationStatus.COMPLETED,
                question="Referenced investigation",
                repo_id=repo["repo_id"],  # type: ignore[arg-type]
                snapshot_id=repo["snapshot_id"],  # type: ignore[arg-type]
            )
            inv_unref = _create_investigation(
                db,
                org_id=org_id,
                proj_id=proj.id,
                owner_id=owner_id,
                status=InvestigationStatus.COMPLETED,
                question="Unreferenced investigation",
                repo_id=repo["repo_id"],  # type: ignore[arg-type]
                snapshot_id=repo["snapshot_id"],  # type: ignore[arg-type]
            )
            db.commit()

        url = f"/api/v1/organizations/{org_id}/projects/{proj.id}/proposals"
        resp = owner_client.post(
            url,
            json={
                "repository_id": str(repo["repo_id"]),
                "source_investigation_id": str(inv_ref.id),
                "source_snapshot_id": str(repo["snapshot_id"]),
                "action_type": "MODIFY_FILE",
                "title": "Linked proposal",
                "description": "Linked to inv_ref",
                "target_branch": "main",
                "base_commit_sha": "1" * 40,
                "file_operations": [
                    {
                        "path": "main.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": "2" * 40,
                        "proposed_content": "def f():\n    return 30\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        )
        assert resp.status_code == 201, resp.text
        prop_id = uuid.UUID(resp.json()["id"])

        # Direct deletion of referenced investigation MUST fail (neither SET NULL nor orphan)
        with factory() as db:
            with pytest.raises(DBAPIError):
                db.execute(delete(Investigation).where(Investigation.id == inv_ref.id))
                db.flush()
            db.rollback()

            # Proposal provenance & integrity remain intact
            prop = db.get(ActionProposal, prop_id)
            assert prop is not None
            assert prop.source_investigation_id == inv_ref.id
            assert verify_proposal_payload_integrity(prop).valid is True

            # Unreferenced investigation deletes cleanly
            db.execute(delete(Investigation).where(Investigation.id == inv_unref.id))
            db.commit()
            assert db.get(Investigation, inv_unref.id) is None

        # Deleting the entire parent Project cascades cleanly even with linked rows
        with factory() as db:
            org = db.get(Organization, org_id)
            assert org is not None
            ProjectService(db).delete_project(org, proj.id, actor_user_id=owner_id)
            assert db.scalar(select(ActionProposal).where(ActionProposal.id == prop_id)) is None
            assert db.scalar(select(Investigation).where(Investigation.id == inv_ref.id)) is None


def test_pr_body_renders_actual_evidence_refs_lines_commits_and_findings() -> None:
    """Verify ActionExecutor._build_pr_body outputs real [E#] refs, lines, commits & findings."""
    settings = _test_settings()
    executor = ActionExecutor(settings=settings, session_factory=None)  # type: ignore[arg-type]
    plan = _ExecutionPlan(
        organization_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        repository_id=uuid.uuid4(),
        proposal_id=uuid.uuid4(),
        execution_id=uuid.uuid4(),
        job_id=uuid.uuid4(),
        integration_id=uuid.uuid4(),
        installation_id=123,
        github_repository_id=456,
        owner_name="hmmmmubashir",
        repo_name="opspilot-sandbox-test",
        default_branch="main",
        target_branch="main",
        base_commit_sha="029b45cc5411e25d7209845f9741f6b355cd975a",
        snapshot_tree_sha="6376bf6bf81f6925c98e064f08e18dae65b330ac",
        github_branch_name="opspilot/proposal-test",
        approved_payload_sha256="a" * 64,
        title="Enforce MAX_RETRY_DELAY_SECONDS",
        description="Cap retry delay at 30s.",
        source_investigation_id=uuid.UUID("52ea25c7-58bf-4261-bcc9-e367d2df353b"),
        file_operations=[
            ProposedFileOperation(
                path="main.py",
                operation_type=ProposalActionType.MODIFY_FILE.value,
                expected_blob_sha="9a6a8f5c6a4f29c7e7031a15a8b2b6baa38c4f21",
                proposed_content="return 30\n",
            )
        ],
        pull_request_spec=None,
        evidence_refs=[
            {
                "evidence_ref": "E1",
                "file_path": "main.py",
                "start_line": 5,
                "end_line": 11,
                "commit_sha": "029b45cc5411e25d7209845f9741f6b355cd975a",
            },
            {
                "evidence_ref": "E2",
                "file_path": "docs/retry-policy.md",
                "start_line": 3,
                "end_line": 18,
                "commit_sha": None,
            },
        ],
        current_stage=ExecutionStage.PULL_REQUEST_CREATED,
        resulting_tree_sha=None,
        resulting_commit_sha=None,
        created_pull_request_number=None,
        finding_summaries=[
            {
                "id": str(uuid.uuid4()),
                "title": "Implementation omits MAX_RETRY_DELAY_SECONDS cap",
                "support_status": "supported",
                "finding_type": "verified_finding",
            }
        ],
    )

    body = executor._build_pr_body(plan)
    assert "- `[E1]` `main.py:5-11` @ `029b45cc`" in body
    assert "- `[E2]` `docs/retry-policy.md:3-18`" in body
    assert "`EVIDENCE`" not in body
    assert "### Linked Investigation Findings" in body
    assert "Implementation omits MAX_RETRY_DELAY_SECONDS cap" in body
    assert "Investigation-ID: 52ea25c7-58bf-4261-bcc9-e367d2df353b" in body
