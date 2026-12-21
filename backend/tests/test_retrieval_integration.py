"""PostgreSQL + pgvector + OSKE integration, security, version, and benchmark tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import delete
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.ai.oske.parsing import build_default_parser_registry
from app.ai.oske.resolution import SnapshotFileParseInput, build_oske_graph
from app.ai.rag.embeddings import (
    DeterministicTestEmbeddingProvider,
    OllamaEmbeddingProvider,
    build_document_embedding_input,
)
from app.ai.retrieval import (
    LaneStatus,
    RetrievalOrchestrator,
    build_default_hybrid_benchmark_fixture,
    evaluate_retrieval_ablations,
)
from app.api.deps import get_retrieval_embedding_provider
from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.db.session import get_db
from app.main import create_app
from app.models.document import DocumentStatus
from app.models.document_chunk import DocumentChunk, DocumentChunkKind
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.oske import (
    CodeAnalysisStatus,
    CodeRelationship,
    CodeRelationshipType,
    RelationshipProvenance,
    RelationshipResolutionStatus,
    RepositorySnapshotStatus,
)
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.models.user import User
from app.repositories.document_repository import DocumentRepository
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _settings(**overrides: object) -> Settings:
    base = load_app_settings()
    update_map: dict[str, object] = {
        "app_env": "test",
        "log_level": "WARNING",
        "auth_rate_limit_enabled": False,
        "redis_db": 15,
        "celery_broker_db": 15,
        "ai_embedding_provider": "deterministic",
        "ai_embedding_model": "nomic-embed-text:v1.5",
        "ai_embedding_model_revision": "v1.5",
        "ai_chunker_version": "v1",
        "ai_retrieval_rate_limit": 50,
        "ai_retrieval_rate_limit_window_seconds": 60,
    }
    update_map.update(overrides)
    return base.model_copy(update=update_map)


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


def _seed_chunk(
    db: Session,
    *,
    provider: DeterministicTestEmbeddingProvider,
    org_id: uuid.UUID,
    proj_id: uuid.UUID,
    doc_id: uuid.UUID,
    ver_id: uuid.UUID,
    chunk_index: int,
    chunk_kind: str,
    section_path: str | None,
    language: str | None,
    start_line: int,
    end_line: int,
    content: str,
    context_prefix: str | None = None,
    model_name: str = "nomic-embed-text:v1.5",
    model_revision: str = "v1.5",
    chunker_version: str = "v1",
    metadata_json: dict[str, object] | None = None,
) -> DocumentChunk:
    canonical = build_document_embedding_input(content, context_prefix=context_prefix)
    vec = provider.embed_document(content, context_prefix=context_prefix)
    row = DocumentChunk(
        organization_id=org_id,
        project_id=proj_id,
        document_id=doc_id,
        document_version_id=ver_id,
        chunk_index=chunk_index,
        chunk_kind=chunk_kind,
        section_path=section_path,
        language=language,
        start_line=start_line,
        end_line=end_line,
        token_count=max(1, len(content.split())),
        content=content,
        context_prefix=context_prefix,
        chunk_hash=canonical.chunk_hash,
        embedding_input_hash=canonical.embedding_input_hash,
        embedding_model=model_name,
        embedding_model_revision=model_revision,
        embedding_dim=768,
        chunker_version=chunker_version,
        embedding=vec,
        metadata_json=metadata_json or {},
    )
    db.add(row)
    db.flush()
    return row


def _build_fixture_corpus(factory: sessionmaker[Session]) -> dict[str, uuid.UUID]:
    provider = DeterministicTestEmbeddingProvider(model_revision="v1.5")
    registry = build_default_parser_registry()
    suffix = uuid.uuid4().hex[:8]

    tokens_v1_code = "\n".join(
        [
            "class TokenVerifier:",
            "    def validate_signature(self, token: str) -> bool:",
            "        return token.startswith('signed_')",
            "",
            "def verify_token(token: str) -> bool:",
            "    verifier = TokenVerifier()",
            "    return verifier.validate_signature(token)",
        ]
    )
    ctrl_v1_code = "\n".join(
        [
            "def legacy_helper() -> str:",
            "    return 'LEGACY_COMMIT_1_ONLY'",
        ]
    )
    ctrl_v2_code = "\n".join(
        [
            "from src.auth.tokens import verify_token",
            "",
            "class SessionController:",
            "    def handle_login(self, raw_token: str) -> bool:",
            "        return self._dispatch(raw_token)",
            "",
            "    def _dispatch(self, token: str) -> bool:",
            "        return verify_token(token)",
        ]
    )
    deleted_v1_code = "def removed_legacy_route():\n    return 'DELETED_IN_COMMIT_2'\n"
    runbook_v1_text = "OBSOLETE_RUNBOOK_V1: Old deprecated guidance."
    runbook_v2_text = "\n".join(
        [
            "# Session Security Incident Runbook",
            "",
            "Error code ERR_SESSION_ROTATION_REUSE triggers immediate token family revocation.",
            "Mitigation step: inspect SessionController and audit refresh cookies.",
        ]
    )
    other_org_text = "TENANT_B_SECRET: Must never leak into Organization A search."
    other_proj_text = "PROJECT_A2_SECRET: Must never leak into Project A1 search."

    with factory() as db:
        org_a = Organization(name=f"Ret Org A {suffix}", slug=f"ret-org-a-{suffix}")
        org_b = Organization(name=f"Ret Org B {suffix}", slug=f"ret-org-b-{suffix}")
        db.add_all([org_a, org_b])
        db.flush()

        proj_a = Project(organization_id=org_a.id, name="Proj A", slug=f"proj-a-{suffix}")
        proj_a2 = Project(organization_id=org_a.id, name="Proj A2", slug=f"proj-a2-{suffix}")
        proj_b = Project(organization_id=org_b.id, name="Proj B", slug=f"proj-b-{suffix}")
        db.add_all([proj_a, proj_a2, proj_b])
        db.flush()

        base_gh = 610_000 + int(suffix[:4], 16)
        repo_a = Repository(
            organization_id=org_a.id,
            project_id=proj_a.id,
            integration_id=None,
            github_repo_id=base_gh,
            owner_name="acme",
            repo_name="auth-service",
            full_name="acme/auth-service",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/auth-service",
            index_status=RepositoryIndexStatus.READY.value,
        )
        repo_no_oske = Repository(
            organization_id=org_a.id,
            project_id=proj_a.id,
            integration_id=None,
            github_repo_id=base_gh + 1,
            owner_name="acme",
            repo_name="docs-helper",
            full_name="acme/docs-helper",
            default_branch="main",
            is_private=False,
            html_url="https://github.com/acme/docs-helper",
            index_status=RepositoryIndexStatus.READY.value,
        )
        repo_b = Repository(
            organization_id=org_b.id,
            project_id=proj_b.id,
            integration_id=None,
            github_repo_id=base_gh + 2,
            owner_name="other",
            repo_name="secret",
            full_name="other/secret",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/other/secret",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add_all([repo_a, repo_no_oske, repo_b])
        db.flush()

        doc_repo = DocumentRepository(db)
        oske_repo = OSKERepository(db)

        # Uploaded doc v1 (stale) -> v2 (current)
        doc_rb = doc_repo.create_uploaded_document(
            organization_id=org_a.id,
            project_id=proj_a.id,
            title="Security Runbook",
            file_path="docs/runbook.md",
            mime_type="text/markdown",
            language="markdown",
            raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            raw_file_size_bytes=200,
            raw_storage_key=f"orgs/{org_a.id}/projects/{proj_a.id}/uploads/rb.bin",
            created_by_user_id=None,
        )
        doc_rb.status = DocumentStatus.INDEXED.value
        rb_v1 = doc_repo.add_new_version(
            organization_id=org_a.id,
            project_id=proj_a.id,
            document_id=doc_rb.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text=runbook_v1_text,
            size_bytes=len(runbook_v1_text),
            line_count=1,
            page_count=2,
        )
        rb_v2 = doc_repo.add_new_version(
            organization_id=org_a.id,
            project_id=proj_a.id,
            document_id=doc_rb.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text=runbook_v2_text,
            size_bytes=len(runbook_v2_text),
            line_count=4,
            page_count=4,
        )

        # Deleted uploaded document (must stay excluded)
        doc_del = doc_repo.create_uploaded_document(
            organization_id=org_a.id,
            project_id=proj_a.id,
            title="Deleted Guide",
            file_path="docs/deleted.md",
            mime_type="text/markdown",
            language="markdown",
            raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            raw_file_size_bytes=50,
            raw_storage_key=f"orgs/{org_a.id}/projects/{proj_a.id}/uploads/del.bin",
            created_by_user_id=None,
        )
        doc_del.status = DocumentStatus.DELETED.value
        del_v1 = doc_repo.add_new_version(
            organization_id=org_a.id,
            project_id=proj_a.id,
            document_id=doc_del.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="DELETED_DOC_SHOULD_NOT_APPEAR verify_token",
            size_bytes=42,
            line_count=1,
        )

        # Repo files across Snapshot 1 and Snapshot 2
        f_tokens = doc_repo.upsert_repo_file(
            organization_id=org_a.id,
            project_id=proj_a.id,
            repository_id=repo_a.id,
            file_path="src/auth/tokens.py",
            title="tokens.py",
            language="python",
            mime_type="text/x-python",
            commit_sha="commit_1",
            status=DocumentStatus.INDEXED,
        )
        v_tokens_1 = doc_repo.add_new_version(
            organization_id=org_a.id,
            project_id=proj_a.id,
            document_id=f_tokens.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text=tokens_v1_code,
            size_bytes=len(tokens_v1_code),
            line_count=7,
            git_blob_sha="blob_tok_1",
            commit_sha="commit_1",
        )

        f_ctrl = doc_repo.upsert_repo_file(
            organization_id=org_a.id,
            project_id=proj_a.id,
            repository_id=repo_a.id,
            file_path="src/auth/controller.py",
            title="controller.py",
            language="python",
            mime_type="text/x-python",
            commit_sha="commit_1",
            status=DocumentStatus.INDEXED,
        )
        v_ctrl_1 = doc_repo.add_new_version(
            organization_id=org_a.id,
            project_id=proj_a.id,
            document_id=f_ctrl.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text=ctrl_v1_code,
            size_bytes=len(ctrl_v1_code),
            line_count=2,
            git_blob_sha="blob_ctrl_1",
            commit_sha="commit_1",
        )
        v_ctrl_2 = doc_repo.add_new_version(
            organization_id=org_a.id,
            project_id=proj_a.id,
            document_id=f_ctrl.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text=ctrl_v2_code,
            size_bytes=len(ctrl_v2_code),
            line_count=8,
            git_blob_sha="blob_ctrl_2",
            commit_sha="commit_2",
        )

        f_removed = doc_repo.upsert_repo_file(
            organization_id=org_a.id,
            project_id=proj_a.id,
            repository_id=repo_a.id,
            file_path="src/legacy/deprecated.py",
            title="deprecated.py",
            language="python",
            mime_type="text/x-python",
            commit_sha="commit_1",
            status=DocumentStatus.DELETED,
        )
        v_removed_1 = doc_repo.add_new_version(
            organization_id=org_a.id,
            project_id=proj_a.id,
            document_id=f_removed.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text=deleted_v1_code,
            size_bytes=len(deleted_v1_code),
            line_count=2,
            git_blob_sha="blob_rem_1",
            commit_sha="commit_1",
        )

        # File in repo_no_oske (no OSKE run)
        f_helper = doc_repo.upsert_repo_file(
            organization_id=org_a.id,
            project_id=proj_a.id,
            repository_id=repo_no_oske.id,
            file_path="scripts/helper.py",
            title="helper.py",
            language="python",
            mime_type="text/x-python",
            commit_sha="h1",
            status=DocumentStatus.INDEXED,
        )
        v_helper_1 = doc_repo.add_new_version(
            organization_id=org_a.id,
            project_id=proj_a.id,
            document_id=f_helper.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="def helper_note():\n    return 'helper'\n",
            size_bytes=36,
            line_count=2,
            git_blob_sha="blob_h1",
            commit_sha="h1",
        )

        # Project A2 isolated doc
        doc_a2 = doc_repo.create_uploaded_document(
            organization_id=org_a.id,
            project_id=proj_a2.id,
            title="A2 Doc",
            file_path="a2.md",
            mime_type="text/markdown",
            language="markdown",
            raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            raw_file_size_bytes=40,
            raw_storage_key=f"orgs/{org_a.id}/projects/{proj_a2.id}/uploads/a2.bin",
            created_by_user_id=None,
        )
        doc_a2.status = DocumentStatus.INDEXED.value
        v_a2 = doc_repo.add_new_version(
            organization_id=org_a.id,
            project_id=proj_a2.id,
            document_id=doc_a2.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text=other_proj_text,
            size_bytes=len(other_proj_text),
            line_count=1,
        )

        # Org B isolated repo/doc
        f_b = doc_repo.upsert_repo_file(
            organization_id=org_b.id,
            project_id=proj_b.id,
            repository_id=repo_b.id,
            file_path="secret.py",
            title="secret.py",
            language="python",
            mime_type="text/x-python",
            commit_sha="cb1",
            status=DocumentStatus.INDEXED,
        )
        v_b = doc_repo.add_new_version(
            organization_id=org_b.id,
            project_id=proj_b.id,
            document_id=f_b.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text=other_org_text,
            size_bytes=len(other_org_text),
            line_count=1,
            git_blob_sha="blob_b",
            commit_sha="cb1",
        )

        # Snapshots: snap_1 (COMPLETE), snap_2 (COMPLETE, newer), snap_3 (INCOMPLETE, newest)
        snap_1 = oske_repo.record_snapshot_with_manifest(
            organization_id=org_a.id,
            project_id=proj_a.id,
            repository_id=repo_a.id,
            commit_sha="commit_1",
            tree_sha="tree_1",
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=3,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=f_tokens.id,
                    document_version_id=v_tokens_1.id,
                    file_path="src/auth/tokens.py",
                    git_blob_sha="blob_tok_1",
                    language="python",
                ),
                SnapshotManifestEntryInput(
                    document_id=f_ctrl.id,
                    document_version_id=v_ctrl_1.id,
                    file_path="src/auth/controller.py",
                    git_blob_sha="blob_ctrl_1",
                    language="python",
                ),
                SnapshotManifestEntryInput(
                    document_id=f_removed.id,
                    document_version_id=v_removed_1.id,
                    file_path="src/legacy/deprecated.py",
                    git_blob_sha="blob_rem_1",
                    language="python",
                ),
            ],
        )
        # Ensure snap_1 older than snap_2 deterministically
        snap_2 = oske_repo.record_snapshot_with_manifest(
            organization_id=org_a.id,
            project_id=proj_a.id,
            repository_id=repo_a.id,
            commit_sha="commit_2",
            tree_sha="tree_2",
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=2,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=f_tokens.id,
                    document_version_id=v_tokens_1.id,
                    file_path="src/auth/tokens.py",
                    git_blob_sha="blob_tok_1",
                    language="python",
                ),
                SnapshotManifestEntryInput(
                    document_id=f_ctrl.id,
                    document_version_id=v_ctrl_2.id,
                    file_path="src/auth/controller.py",
                    git_blob_sha="blob_ctrl_2",
                    language="python",
                ),
            ],
        )
        snap_3_inc = oske_repo.record_snapshot_with_manifest(
            organization_id=org_a.id,
            project_id=proj_a.id,
            repository_id=repo_a.id,
            commit_sha="commit_3_incomplete",
            tree_sha="tree_3_incomplete",
            status=RepositorySnapshotStatus.INCOMPLETE,
            expected_file_count=2,
            manifest_entries=[],
        )
        # Set explicit chronological ordering for latest-snapshot tie safety
        t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
        snap_1.created_at = t0
        snap_2.created_at = t0.replace(hour=11)
        snap_3_inc.created_at = t0.replace(hour=12)

        snap_helper = oske_repo.record_snapshot_with_manifest(
            organization_id=org_a.id,
            project_id=proj_a.id,
            repository_id=repo_no_oske.id,
            commit_sha="h1",
            tree_sha="th1",
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=1,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=f_helper.id,
                    document_version_id=v_helper_1.id,
                    file_path="scripts/helper.py",
                    git_blob_sha="blob_h1",
                    language="python",
                )
            ],
        )
        snap_b = oske_repo.record_snapshot_with_manifest(
            organization_id=org_b.id,
            project_id=proj_b.id,
            repository_id=repo_b.id,
            commit_sha="cb1",
            tree_sha="tb1",
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=1,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=f_b.id,
                    document_version_id=v_b.id,
                    file_path="secret.py",
                    git_blob_sha="blob_b",
                    language="python",
                )
            ],
        )
        db.flush()

        # Note: f_removed stays INDEXED so snap_1 includes it while snap_2 omits it cleanly.
        f_removed.status = DocumentStatus.INDEXED.value

        # Build OSKE graphs for snap_1 and snap_2 independently
        for snap_obj, manifest_pairs_src in (
            (
                snap_1,
                [
                    (f_tokens.id, v_tokens_1, "src/auth/tokens.py", tokens_v1_code),
                    (f_ctrl.id, v_ctrl_1, "src/auth/controller.py", ctrl_v1_code),
                    (f_removed.id, v_removed_1, "src/legacy/deprecated.py", deleted_v1_code),
                ],
            ),
            (
                snap_2,
                [
                    (f_tokens.id, v_tokens_1, "src/auth/tokens.py", tokens_v1_code),
                    (f_ctrl.id, v_ctrl_2, "src/auth/controller.py", ctrl_v2_code),
                ],
            ),
        ):
            run = oske_repo.create_analysis_run(
                organization_id=org_a.id,
                project_id=proj_a.id,
                repository_id=repo_a.id,
                snapshot_id=snap_obj.id,
                parser_version="oske-ts-v1",
                grammar_fingerprint=registry.grammar_fingerprint,
                started_at=datetime.now(UTC),
            )
            mf_map = {
                mf.file_path: mf
                for mf, _ in oske_repo.list_snapshot_manifest_with_versions(org_a.id, snap_obj.id)
            }
            parse_inputs = [
                SnapshotFileParseInput(
                    manifest_file=mf_map[fpath],
                    version=ver_obj,
                    parse_result=registry.parse_source(path=fpath, content_text=code_txt),
                )
                for _doc_id, ver_obj, fpath, code_txt in manifest_pairs_src
            ]
            graph = build_oske_graph(
                organization_id=org_a.id,
                project_id=proj_a.id,
                repository_id=repo_a.id,
                repository_full_name=repo_a.full_name,
                snapshot_id=snap_obj.id,
                analysis_run_id=run.id,
                file_inputs=parse_inputs,
            )
            # Also add one explicit ambiguous edge on snap_2 to verify provenance fidelity
            if snap_obj.id == snap_2.id:
                dispatch_ent = next(e for e in graph.entities if e.name == "_dispatch")
                graph.relationships.append(
                    CodeRelationship(
                        organization_id=org_a.id,
                        project_id=proj_a.id,
                        repository_id=repo_a.id,
                        snapshot_id=snap_obj.id,
                        analysis_run_id=run.id,
                        source_entity_id=dispatch_ent.id,
                        target_entity_id=None,
                        relationship_type=CodeRelationshipType.CALLS.value,
                        relationship_fingerprint=uuid.uuid4().hex,
                        target_name="overloaded_hook",
                        source_path="src/auth/controller.py",
                        start_line=8,
                        end_line=8,
                        resolution_status=RelationshipResolutionStatus.AMBIGUOUS.value,
                        resolution_provenance=RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                    )
                )
            oske_repo.persist_entities_and_relationships(
                entities=graph.entities,
                relationships=graph.relationships,
            )
            run.status = CodeAnalysisStatus.COMPLETED.value
            run.completed_at = datetime.now(UTC)
            run.entities_count = len(graph.entities)
            run.relationships_count = len(graph.relationships)

        # Seed chunks (including stale model revision & wrong chunker to test strict filters)
        _seed_chunk(
            db,
            provider=provider,
            org_id=org_a.id,
            proj_id=proj_a.id,
            doc_id=f_tokens.id,
            ver_id=v_tokens_1.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
            section_path="TokenVerifier.validate_signature",
            language="python",
            start_line=1,
            end_line=7,
            content=tokens_v1_code,
            context_prefix="src/auth/tokens.py",
        )
        # Incompatible model revision chunk that MUST NOT match active v1.5 queries
        _seed_chunk(
            db,
            provider=provider,
            org_id=org_a.id,
            proj_id=proj_a.id,
            doc_id=f_tokens.id,
            ver_id=v_tokens_1.id,
            chunk_index=99,
            chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
            section_path="stale_rev",
            language="python",
            start_line=1,
            end_line=7,
            content="STALE_MODEL_REVISION_CHUNK verify_token",
            model_revision="v0.9-stale",
        )
        _seed_chunk(
            db,
            provider=provider,
            org_id=org_a.id,
            proj_id=proj_a.id,
            doc_id=f_ctrl.id,
            ver_id=v_ctrl_1.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
            section_path="legacy_helper",
            language="python",
            start_line=1,
            end_line=2,
            content=ctrl_v1_code,
            context_prefix="src/auth/controller.py",
        )
        _seed_chunk(
            db,
            provider=provider,
            org_id=org_a.id,
            proj_id=proj_a.id,
            doc_id=f_ctrl.id,
            ver_id=v_ctrl_2.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
            section_path="SessionController",
            language="python",
            start_line=1,
            end_line=8,
            content=ctrl_v2_code,
            context_prefix="src/auth/controller.py",
        )
        _seed_chunk(
            db,
            provider=provider,
            org_id=org_a.id,
            proj_id=proj_a.id,
            doc_id=f_removed.id,
            ver_id=v_removed_1.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
            section_path="removed_legacy_route",
            language="python",
            start_line=1,
            end_line=2,
            content=deleted_v1_code,
            context_prefix="src/legacy/deprecated.py",
        )
        _seed_chunk(
            db,
            provider=provider,
            org_id=org_a.id,
            proj_id=proj_a.id,
            doc_id=f_helper.id,
            ver_id=v_helper_1.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
            section_path="helper_note",
            language="python",
            start_line=1,
            end_line=2,
            content="def helper_note():\n    return 'helper'\n",
            context_prefix="scripts/helper.py",
        )
        _seed_chunk(
            db,
            provider=provider,
            org_id=org_a.id,
            proj_id=proj_a.id,
            doc_id=doc_rb.id,
            ver_id=rb_v1.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.DOC_SECTION.value,
            section_path="Obsolete",
            language="markdown",
            start_line=1,
            end_line=1,
            content=runbook_v1_text,
        )
        _seed_chunk(
            db,
            provider=provider,
            org_id=org_a.id,
            proj_id=proj_a.id,
            doc_id=doc_rb.id,
            ver_id=rb_v2.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.DOC_SECTION.value,
            section_path="Session Security Incident Runbook",
            language="markdown",
            start_line=1,
            end_line=4,
            content=runbook_v2_text,
            metadata_json={"paragraph_index": 1},
        )
        _seed_chunk(
            db,
            provider=provider,
            org_id=org_a.id,
            proj_id=proj_a.id,
            doc_id=doc_del.id,
            ver_id=del_v1.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.DOC_SECTION.value,
            section_path="Deleted",
            language="markdown",
            start_line=1,
            end_line=1,
            content="DELETED_DOC_SHOULD_NOT_APPEAR verify_token",
        )
        _seed_chunk(
            db,
            provider=provider,
            org_id=org_a.id,
            proj_id=proj_a2.id,
            doc_id=doc_a2.id,
            ver_id=v_a2.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.DOC_SECTION.value,
            section_path="A2",
            language="markdown",
            start_line=1,
            end_line=1,
            content=other_proj_text,
        )
        _seed_chunk(
            db,
            provider=provider,
            org_id=org_b.id,
            proj_id=proj_b.id,
            doc_id=f_b.id,
            ver_id=v_b.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
            section_path="secret",
            language="python",
            start_line=1,
            end_line=1,
            content=other_org_text,
        )

        db.commit()
        return {
            "org_a": org_a.id,
            "org_b": org_b.id,
            "proj_a": proj_a.id,
            "proj_a2": proj_a2.id,
            "proj_b": proj_b.id,
            "repo_a": repo_a.id,
            "repo_no_oske": repo_no_oske.id,
            "repo_b": repo_b.id,
            "snap_1": snap_1.id,
            "snap_2": snap_2.id,
            "snap_3_inc": snap_3_inc.id,
            "snap_helper": snap_helper.id,
            "snap_b": snap_b.id,
            "v_tokens_1": v_tokens_1.id,
            "v_ctrl_1": v_ctrl_1.id,
            "v_ctrl_2": v_ctrl_2.id,
            "rb_v1": rb_v1.id,
            "rb_v2": rb_v2.id,
        }


def test_hybrid_retrieval_versions_lanes_hnsw_partial_failures_and_benchmarks(
    db_engine: Engine,
) -> None:
    """Verify pgvector dense, lexical FTS, OSKE 2-hop structural, RRF, versions, & benchmarks."""
    factory = _session_factory(db_engine)
    settings = _settings()
    provider = DeterministicTestEmbeddingProvider(model_revision="v1.5")
    ids = _build_fixture_corpus(factory)

    try:
        with factory() as db:
            orch = RetrievalOrchestrator(db, settings=settings, embedding_provider=provider)

            # 1. Default project search: COMPLETE commit_2 selected, incomplete commit_3
            #    flagged with warning, tokens.py keeps commit_1, old/deleted absent.
            res = orch.search(
                organization_id=ids["org_a"],
                project_id=ids["proj_a"],
                query="Where does SessionController handle_login call verify_token?",
                limit=10,
            )
            assert any("incomplete snapshot" in w.lower() for w in res.warnings)
            assert any(
                s.snapshot_id == ids["snap_2"] and s.newer_incomplete_exists is True
                for s in res.scope.selected_snapshots
            )

            returned_contents = "\n".join(ev.content for ev in res.evidence)
            assert "LEGACY_COMMIT_1_ONLY" not in returned_contents
            assert "DELETED_IN_COMMIT_2" not in returned_contents
            assert "OBSOLETE_RUNBOOK_V1" not in returned_contents
            assert "DELETED_DOC_SHOULD_NOT_APPEAR" not in returned_contents
            assert "STALE_MODEL_REVISION_CHUNK" not in returned_contents
            assert "TENANT_B_SECRET" not in returned_contents
            assert "PROJECT_A2_SECRET" not in returned_contents

            by_path = {ev.file_path: ev for ev in res.evidence}
            assert "src/auth/controller.py" in by_path
            assert "src/auth/tokens.py" in by_path

            # Unchanged file in commit_2 preserves snapshot commit_2 + version commit commit_1!
            tok_ev = by_path["src/auth/tokens.py"]
            assert tok_ev.repository_snapshot_id == ids["snap_2"]
            assert tok_ev.commit_sha == "commit_2"
            assert tok_ev.document_version_commit_sha == "commit_1"
            assert tok_ev.document_version_id == ids["v_tokens_1"]

            # Structural lane mapped SessionController -> _dispatch -> verify_token via 2 hops!
            assert tok_ev.structural_rank is not None
            assert len(tok_ev.matched_entity_ids) >= 1
            assert len(tok_ev.matched_relationship_ids) >= 1

            # Dense HNSW strict_order GUC configured cleanly
            dense_trace = next(lr for lr in res.lane_results if lr.lane == "dense")
            assert dense_trace.status == LaneStatus.AVAILABLE.value
            assert dense_trace.metadata["hnsw_configured"] is True
            assert dense_trace.metadata["hnsw_iterative_scan"] == "strict_order"
            assert dense_trace.metadata["underfilled"] is True

            # 2. Lexical OR-relaxed fallback + error-code matching + uploaded PDF page metadata
            lex_res = orch.search(
                organization_id=ids["org_a"],
                project_id=ids["proj_a"],
                query="ERR_SESSION_ROTATION_REUSE incident nonmatchingword",
                source_scope="docs",
                limit=5,
            )
            assert any(ev.document_version_id == ids["rb_v2"] for ev in lex_res.evidence)
            rb_ev = next(ev for ev in lex_res.evidence if ev.document_version_id == ids["rb_v2"])
            assert rb_ev.metadata_json["total_pages"] == 4
            assert rb_ev.metadata_json["paragraph_index"] == 1
            struct_trace = next(lr for lr in lex_res.lane_results if lr.lane == "structural")
            assert struct_trace.status == LaneStatus.SKIPPED.value

            # 3. Historical snapshot search (snap_1): returns legacy_helper + deprecated.py
            hist_res = orch.search(
                organization_id=ids["org_a"],
                project_id=ids["proj_a"],
                repository_id=ids["repo_a"],
                snapshot_id=ids["snap_1"],
                query="legacy_helper removed_legacy_route",
                limit=5,
            )
            hist_paths = {ev.file_path for ev in hist_res.evidence}
            assert "src/auth/controller.py" in hist_paths
            assert "src/legacy/deprecated.py" in hist_paths
            assert all(ev.commit_sha == "commit_1" for ev in hist_res.evidence)
            assert all(ev.repository_snapshot_id == ids["snap_1"] for ev in hist_res.evidence)

            # 4. Repository without OSKE run still succeeds cleanly via dense + lexical
            no_oske_res = orch.search(
                organization_id=ids["org_a"],
                project_id=ids["proj_a"],
                repository_id=ids["repo_no_oske"],
                query="helper_note",
                limit=5,
            )
            assert len(no_oske_res.evidence) == 1
            assert (
                next(lr for lr in no_oske_res.lane_results if lr.lane == "structural").status
                == LaneStatus.UNAVAILABLE.value
            )

            # 5. Ollama unavailable (probe_ollama=False) -> Dense unavailable, Lexical+OSKE succeed
            def _unreachable(_req: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("connection refused")

            dead_ollama = OllamaEmbeddingProvider(
                base_url="http://127.0.0.1:11434",
                http_client=httpx.Client(
                    base_url="http://127.0.0.1:11434",
                    transport=httpx.MockTransport(_unreachable),
                ),
            )
            partial_orch = RetrievalOrchestrator(
                db,
                settings=settings,
                embedding_provider=dead_ollama,
            )
            partial_res = partial_orch.search(
                organization_id=ids["org_a"],
                project_id=ids["proj_a"],
                query="TokenVerifier validate_signature",
                limit=5,
            )
            dead_ollama.close()
            assert len(partial_res.evidence) >= 1
            assert (
                next(lr for lr in partial_res.lane_results if lr.lane == "dense").status
                == LaneStatus.UNAVAILABLE.value
            )

            # 6. SQL injection string is strictly parameterized
            sqli_res = orch.search(
                organization_id=ids["org_a"],
                project_id=ids["proj_a"],
                query="'; DROP TABLE document_chunks; --",
                limit=5,
            )
            assert sqli_res.query == "'; DROP TABLE document_chunks; --"

            # 7. Benchmark ablations (dense, lexical, structural, dense+lexical, hybrid_all)
            summaries = evaluate_retrieval_ablations(
                db,
                settings=settings,
                embedding_provider=provider,
                organization_id=ids["org_a"],
                project_id=ids["proj_a"],
                dataset=build_default_hybrid_benchmark_fixture(),
                k=5,
            )
            assert set(summaries.keys()) == {
                "dense_only",
                "lexical_only",
                "structural_only",
                "dense_lexical",
                "hybrid_all",
            }
            assert summaries["hybrid_all"].case_count == 4
            assert summaries["hybrid_all"].mean_recall_at_k > 0.5
            assert summaries["hybrid_all"].mrr > 0.5
    finally:
        with factory() as cleanup:
            cleanup.execute(
                delete(Organization).where(Organization.id.in_([ids["org_a"], ids["org_b"]]))
            )
            cleanup.commit()


def test_knowledge_search_api_security_rbac_csrf_rate_limit_and_all_lanes_failed(
    db_engine: Engine,
) -> None:
    """Verify /knowledge/search RBAC, CSRF, 404 IDOR, 409 incomplete, 429 rate-limit, and 503."""
    factory = _session_factory(db_engine)
    provider = DeterministicTestEmbeddingProvider(model_revision="v1.5")
    ids = _build_fixture_corpus(factory)
    settings = _settings(auth_rate_limit_enabled=True, ai_retrieval_rate_limit=10)
    redis_client = Redis(
        host=settings.redis_host, port=settings.redis_port, db=15, decode_responses=True
    )
    redis_client.flushdb()

    app = create_app(settings)

    def _override_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_retrieval_embedding_provider] = lambda: provider

    c_owner = TestClient(app)
    c_viewer = TestClient(app)
    c_outsider = TestClient(app)
    suffix = uuid.uuid4().hex[:8]
    created_user_ids: list[uuid.UUID] = []
    created_org_ids: list[uuid.UUID] = [ids["org_a"], ids["org_b"]]

    try:
        uid_owner, personal_org_owner = _register_user(c_owner, f"ret-owner-{suffix}@example.com")
        uid_viewer, personal_org_viewer = _register_user(
            c_viewer, f"ret-viewer-{suffix}@example.com"
        )
        uid_out, personal_org_out = _register_user(c_outsider, f"ret-out-{suffix}@example.com")
        created_user_ids.extend([uid_owner, uid_viewer, uid_out])
        created_org_ids.extend([personal_org_owner, personal_org_viewer, personal_org_out])

        with factory() as db:
            db.add_all(
                [
                    Membership(
                        organization_id=ids["org_a"],
                        user_id=uid_owner,
                        role=MembershipRole.OWNER.value,
                    ),
                    Membership(
                        organization_id=ids["org_a"],
                        user_id=uid_viewer,
                        role=MembershipRole.VIEWER.value,
                    ),
                ]
            )
            db.commit()

        url = f"/api/v1/organizations/{ids['org_a']}/projects/{ids['proj_a']}/knowledge/search"
        csrf_owner = c_owner.cookies.get("opspilot_csrf") or ""
        csrf_viewer = c_viewer.cookies.get("opspilot_csrf") or ""
        csrf_out = c_outsider.cookies.get("opspilot_csrf") or ""

        # Missing CSRF -> 403
        assert c_viewer.post(url, json={"query": "verify_token"}).status_code == 403

        # Viewer allowed -> 200 OK with clean citation response (no raw vectors!)
        v_resp = c_viewer.post(
            url,
            json={"query": "verify_token", "limit": 5},
            headers={"X-CSRF-Token": csrf_viewer},
        )
        assert v_resp.status_code == 200
        body = v_resp.json()
        assert len(body["evidence"]) >= 1
        assert "embedding" not in body["evidence"][0]
        assert body["active_embedding"]["embedding_model"] == "nomic-embed-text:v1.5"
        assert body["rrf_k"] == 60

        # Outsider blocked cleanly with 404 (anti-enumeration)
        assert (
            c_outsider.post(
                url,
                json={"query": "verify_token"},
                headers={"X-CSRF-Token": csrf_out},
            ).status_code
            == 404
        )

        # Cross-tenant / invalid snapshot -> 404
        assert (
            c_owner.post(
                url,
                json={
                    "query": "verify_token",
                    "repository_id": str(ids["repo_a"]),
                    "snapshot_id": str(ids["snap_b"]),
                },
                headers={"X-CSRF-Token": csrf_owner},
            ).status_code
            == 404
        )

        # Incomplete explicit snapshot -> 409 Conflict
        assert (
            c_owner.post(
                url,
                json={
                    "query": "verify_token",
                    "repository_id": str(ids["repo_a"]),
                    "snapshot_id": str(ids["snap_3_inc"]),
                },
                headers={"X-CSRF-Token": csrf_owner},
            ).status_code
            == 409
        )

        # Empty query -> 422
        assert (
            c_owner.post(
                url,
                json={"query": "   "},
                headers={"X-CSRF-Token": csrf_owner},
            ).status_code
            == 422
        )

        # Rate limit enforced after configured quota (10 calls) -> 429
        redis_client.flushdb()
        for _ in range(10):
            ok_rl = c_owner.post(
                url,
                json={"query": "TokenVerifier"},
                headers={"X-CSRF-Token": csrf_owner},
            )
            assert ok_rl.status_code == 200
        limited = c_owner.post(
            url,
            json={"query": "TokenVerifier"},
            headers={"X-CSRF-Token": csrf_owner},
        )
        assert limited.status_code == 429

        # Reset rate limits & simulate ALL lanes unavailable -> 503
        redis_client.flushdb()
        with (
            patch(
                "app.ai.retrieval.dense.DenseRetriever.search",
                side_effect=lambda *a, **kw: _unavail_lane("dense"),
            ),
            patch(
                "app.ai.retrieval.lexical.LexicalRetriever.search",
                side_effect=lambda *a, **kw: _unavail_lane("lexical"),
            ),
            patch(
                "app.ai.retrieval.structural.StructuralRetriever.search",
                side_effect=lambda *a, **kw: _unavail_lane("structural"),
            ),
        ):
            r503 = c_owner.post(
                url,
                json={"query": "TokenVerifier"},
                headers={"X-CSRF-Token": csrf_owner},
            )
            assert r503.status_code == 503
    finally:
        app.dependency_overrides.clear()
        redis_client.flushdb()
        redis_client.close()
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id.in_(created_org_ids)))
            cleanup.execute(delete(User).where(User.id.in_(created_user_ids)))
            cleanup.commit()


def _unavail_lane(name: str):
    from app.ai.retrieval.models import LaneResult

    return LaneResult(
        lane=name,  # type: ignore[arg-type]
        status=LaneStatus.UNAVAILABLE.value,
        warnings=[f"{name} down"],
    )
