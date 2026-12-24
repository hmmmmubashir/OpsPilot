"""Integration tests for scoped MCP tokens API and end-to-end official SDK MCP tools."""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import anyio
from fastapi.testclient import TestClient
from mcp.client.session import ClientSession
from mcp.shared.memory import create_client_server_memory_streams
from redis import Redis
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.rag.embeddings import DeterministicTestEmbeddingProvider, build_document_embedding_input
from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.db.session import get_db
from app.main import create_app
from app.mcp.servers.stdio_server import create_opspilot_mcp_server
from app.models.document import DocumentStatus
from app.models.document_chunk import DocumentChunk, DocumentChunkKind
from app.models.investigation import (
    Investigation,
    InvestigationEvidence,
    InvestigationFinding,
    InvestigationStatus,
)
from app.models.mcp_token import MCPToken
from app.models.membership import Membership
from app.models.organization import Organization
from app.models.oske import (
    CodeAnalysisRun,
    CodeAnalysisStatus,
    CodeEntity,
    CodeEntityType,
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
        "mcp_token_rate_limit": 20,
        "mcp_token_rate_limit_window_seconds": 60,
        "mcp_token_max_per_user_per_project": 20,
    }
    cfg.update(overrides)
    return base.model_copy(update=cfg)


def _register_user(client: TestClient, email: str) -> tuple[uuid.UUID, uuid.UUID]:
    client.get("/api/v1/auth/csrf")
    csrf = client.cookies.get("opspilot_csrf") or ""
    resp = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword!123", "full_name": "MCP Tester"},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 201
    data = resp.json()
    return uuid.UUID(str(data["id"])), uuid.UUID(str(data["organizations"][0]["organization_id"]))


@asynccontextmanager
async def _mcp_client(
    *,
    session_factory: sessionmaker[Session],
    settings: Settings,
    token: str,
):
    embedder = DeterministicTestEmbeddingProvider(
        model_name=settings.ai_embedding_model,
        model_revision=settings.ai_embedding_model_revision,
        dimensions=settings.ai_embedding_dim,
    )
    server = create_opspilot_mcp_server(
        session_factory=session_factory,
        settings=settings,
        token_supplier=lambda: token,
        embedding_provider=embedder,
    )
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        client_read, client_write = client_streams
        server_read, server_write = server_streams
        async with anyio.create_task_group() as tg:
            tg.start_soon(
                server._lowlevel_server.run,
                server_read,
                server_write,
                server._lowlevel_server.create_initialization_options(),
            )
            async with ClientSession(client_read, client_write) as session:
                await session.initialize()
                try:
                    yield session
                finally:
                    tg.cancel_scope.cancel()


def test_mcp_token_rest_api_security_isolation_quota_and_rate_limit(
    db_engine: Engine,
) -> None:
    """Verify CRUD, CSRF, SHA-256 storage, non-REST isolation, cross-user/org protection."""
    factory = _session_factory(db_engine)
    settings = _settings(
        auth_rate_limit_enabled=True, mcp_token_rate_limit=5, mcp_token_max_per_user_per_project=2
    )
    app = create_app(settings=settings)

    def _override_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db
    redis_client = Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        decode_responses=True,
    )
    for k in redis_client.keys("opspilot:ratelimit:*"):
        redis_client.delete(k)
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        with TestClient(app) as client_a, TestClient(app) as client_b:
            user_a, org_a = _register_user(
                client_a, f"mcp-owner-{uuid.uuid4().hex[:6]}@example.com"
            )
            user_b, org_b = _register_user(
                client_b, f"mcp-other-{uuid.uuid4().hex[:6]}@example.com"
            )
            org_ids.extend([org_a, org_b])
            user_ids.extend([user_a, user_b])

            csrf_a = client_a.cookies.get("opspilot_csrf") or ""
            p_resp = client_a.post(
                f"/api/v1/organizations/{org_a}/projects",
                json={"name": "MCP API Project"},
                headers={"X-CSRF-Token": csrf_a},
            )
            assert p_resp.status_code == 201
            proj_a = p_resp.json()["id"]

            # Add user_b as viewer to org_a so user_b shares the project
            csrf_b_add = client_a.post(
                f"/api/v1/organizations/{org_a}/members",
                json={"user_id": str(user_b), "role": "viewer"},
                headers={"X-CSRF-Token": csrf_a},
            )
            # Check endpoint email payload if user_id unsupported
            if csrf_b_add.status_code == 422:
                with factory() as lookup_db:
                    ub = lookup_db.get(User, user_b)
                    assert ub is not None
                    email_b = ub.email
                csrf_b_add = client_a.post(
                    f"/api/v1/organizations/{org_a}/members",
                    json={"email": email_b, "role": "viewer"},
                    headers={"X-CSRF-Token": csrf_a},
                )
            assert csrf_b_add.status_code in (200, 201)

            base_url = f"/api/v1/organizations/{org_a}/projects/{proj_a}/mcp-tokens"

            # CSRF required on POST & DELETE
            assert (
                client_a.post(base_url, json={"name": "No CSRF", "expires_in_days": 30}).status_code
                == 403
            )

            # Invalid TTL rejected cleanly
            assert (
                client_a.post(
                    base_url,
                    json={"name": "Too Long", "expires_in_days": 95},
                    headers={"X-CSRF-Token": csrf_a},
                ).status_code
                == 422
            )

            # Create token 1 & 2 cleanly (returns secret once)
            c1 = client_a.post(
                base_url,
                json={"name": "Laptop Cursor", "expires_in_days": 30},
                headers={"X-CSRF-Token": csrf_a},
            )
            assert c1.status_code == 201
            created_1 = c1.json()
            raw_secret = created_1["token"]
            assert raw_secret.startswith("opmcp_")
            assert created_1["token_prefix"] == raw_secret[:14]
            assert created_1["is_active"] is True

            # Verify DB stores only SHA-256 hash, never plaintext
            with factory() as check_db:
                row = check_db.get(MCPToken, uuid.UUID(created_1["id"]))
                assert row is not None
                assert row.token_hash != raw_secret
                assert len(row.token_hash) == 64

            # GET list never returns plaintext or hash
            listed = client_a.get(base_url)
            assert listed.status_code == 200
            list_body = listed.json()
            assert list_body["total"] == 1
            assert "token" not in list_body["items"][0]
            assert raw_secret not in json.dumps(list_body)

            # MCP token is rejected by regular REST auth endpoints (Bearer & cookie)
            with TestClient(app) as bearer_probe:
                assert (
                    bearer_probe.get(
                        "/api/v1/auth/me",
                        headers={"Authorization": f"Bearer {raw_secret}"},
                    ).status_code
                    == 401
                )
                assert (
                    bearer_probe.get(
                        f"/api/v1/organizations/{org_a}/projects",
                        headers={"Authorization": f"Bearer {raw_secret}"},
                    ).status_code
                    == 401
                )

            # Same-org user_b cannot list or revoke user_a's personal token
            csrf_b = client_b.cookies.get("opspilot_csrf") or ""
            assert client_b.get(base_url).json()["total"] == 0
            assert (
                client_b.delete(
                    f"{base_url}/{created_1['id']}",
                    headers={"X-CSRF-Token": csrf_b},
                ).status_code
                == 404
            )

            # Quota limit enforced (max 2 active)
            c2 = client_a.post(
                base_url,
                json={"name": "Secondary IDE", "expires_in_days": 7},
                headers={"X-CSRF-Token": csrf_a},
            )
            assert c2.status_code == 201
            c3 = client_a.post(
                base_url,
                json={"name": "Exceed Quota", "expires_in_days": 7},
                headers={"X-CSRF-Token": csrf_a},
            )
            assert c3.status_code == 409

            # Rate limit kicks in on 4th mutation within window
            c4 = client_a.delete(
                f"{base_url}/{created_1['id']}",
                headers={"X-CSRF-Token": csrf_a},
            )
            assert c4.status_code == 429

            # Clear rate-limit key & revoke token cleanly
            for k in redis_client.keys("opspilot:ratelimit:mcp_token_manage:*"):
                redis_client.delete(k)

            rev = client_a.delete(
                f"{base_url}/{created_1['id']}",
                headers={"X-CSRF-Token": csrf_a},
            )
            assert rev.status_code == 200
            assert rev.json()["is_active"] is False
            assert rev.json()["revoked_at"] is not None
    finally:
        for k in redis_client.keys("opspilot:ratelimit:*"):
            redis_client.delete(k)
        redis_client.close()
        with factory() as cleanup:
            for oid in org_ids:
                org = cleanup.get(Organization, oid)
                if org is not None:
                    cleanup.delete(org)
            for uid in user_ids:
                usr = cleanup.get(User, uid)
                if usr is not None:
                    cleanup.delete(usr)
            cleanup.commit()


def test_mcp_tools_end_to_end_retrieval_oske_snapshots_and_reports(
    db_engine: Engine,
) -> None:
    """Exercise all 7 MCP tools & resources against real PostgreSQL/pgvector/OSKE data."""
    factory = _session_factory(db_engine)
    settings = _settings()
    app = create_app(settings=settings)

    def _override_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        with TestClient(app) as client:
            user_id, org_id = _register_user(client, f"mcp-e2e-{uuid.uuid4().hex[:6]}@example.com")
            org_ids.append(org_id)
            user_ids.append(user_id)
            csrf = client.cookies.get("opspilot_csrf") or ""

            with factory() as db:
                proj = Project(
                    organization_id=org_id,
                    name="MCP Intelligence",
                    slug=f"mcp-int-{uuid.uuid4().hex[:6]}",
                )
                other_proj = Project(
                    organization_id=org_id,
                    name="Isolated Sibling",
                    slug=f"other-int-{uuid.uuid4().hex[:6]}",
                )
                db.add_all([proj, other_proj])
                db.flush()

                repo = Repository(
                    organization_id=org_id,
                    project_id=proj.id,
                    integration_id=None,
                    github_repo_id=820_000 + int(uuid.uuid4().hex[:4], 16),
                    owner_name="acme",
                    repo_name="gateway",
                    full_name="acme/gateway",
                    default_branch="main",
                    is_private=True,
                    html_url="https://github.com/acme/gateway",
                    index_status=RepositoryIndexStatus.READY.value,
                )
                other_repo = Repository(
                    organization_id=org_id,
                    project_id=other_proj.id,
                    integration_id=None,
                    github_repo_id=830_000 + int(uuid.uuid4().hex[:4], 16),
                    owner_name="acme",
                    repo_name="secret-sibling",
                    full_name="acme/secret-sibling",
                    default_branch="main",
                    is_private=True,
                    html_url="https://github.com/acme/secret-sibling",
                    index_status=RepositoryIndexStatus.READY.value,
                )
                db.add_all([repo, other_repo])
                db.flush()

                doc_repo = DocumentRepository(db)
                oske_repo = OSKERepository(db)
                embedder = DeterministicTestEmbeddingProvider(
                    model_name=settings.ai_embedding_model,
                    model_revision=settings.ai_embedding_model_revision,
                    dimensions=settings.ai_embedding_dim,
                )

                # Historical snapshot v1
                d1 = doc_repo.upsert_repo_file(
                    organization_id=org_id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    file_path="src/legacy_hmac.py",
                    title="legacy_hmac.py",
                    language="python",
                    mime_type="text/x-python",
                    commit_sha="commit_v1",
                    status=DocumentStatus.INDEXED,
                )
                v1_txt = (
                    "def legacy_hmac_check(sig: str) -> bool:\n    return sig.startswith('v1_')\n"
                )
                v1 = doc_repo.add_new_version(
                    organization_id=org_id,
                    project_id=proj.id,
                    document_id=d1.id,
                    content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                    content_text=v1_txt,
                    size_bytes=len(v1_txt),
                    line_count=2,
                    git_blob_sha="blob_v1",
                    commit_sha="commit_v1",
                )
                c1 = build_document_embedding_input(v1_txt, context_prefix="src/legacy_hmac.py")
                db.add(
                    DocumentChunk(
                        organization_id=org_id,
                        project_id=proj.id,
                        document_id=d1.id,
                        document_version_id=v1.id,
                        chunk_index=0,
                        chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
                        section_path="legacy_hmac_check",
                        language="python",
                        start_line=1,
                        end_line=2,
                        token_count=20,
                        content=v1_txt,
                        context_prefix="src/legacy_hmac.py",
                        chunk_hash=c1.chunk_hash,
                        embedding_input_hash=c1.embedding_input_hash,
                        embedding_model=settings.ai_embedding_model,
                        embedding_model_revision=settings.ai_embedding_model_revision,
                        embedding_dim=settings.ai_embedding_dim,
                        chunker_version=settings.ai_chunker_version,
                        embedding=embedder.embed_document(
                            v1_txt, context_prefix="src/legacy_hmac.py"
                        ),
                        metadata_json={"file_path": "src/legacy_hmac.py"},
                    )
                )

                # Current snapshot v2
                d2 = doc_repo.upsert_repo_file(
                    organization_id=org_id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    file_path="src/auth_gateway.py",
                    title="auth_gateway.py",
                    language="python",
                    mime_type="text/x-python",
                    commit_sha="commit_v2",
                    status=DocumentStatus.INDEXED,
                )
                v2_txt = (
                    "class AuthGateway:\n"
                    "    def verify_session_token(self, token: str) -> bool:\n"
                    "        return audit_helper(token)\n\n"
                    "def audit_helper(token: str) -> bool:\n"
                    "    return len(token) > 16\n"
                )
                v2 = doc_repo.add_new_version(
                    organization_id=org_id,
                    project_id=proj.id,
                    document_id=d2.id,
                    content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                    content_text=v2_txt,
                    size_bytes=len(v2_txt),
                    line_count=6,
                    git_blob_sha="blob_v2",
                    commit_sha="commit_v2",
                )
                c2 = build_document_embedding_input(v2_txt, context_prefix="src/auth_gateway.py")
                db.add(
                    DocumentChunk(
                        organization_id=org_id,
                        project_id=proj.id,
                        document_id=d2.id,
                        document_version_id=v2.id,
                        chunk_index=0,
                        chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
                        section_path="verify_session_token",
                        language="python",
                        start_line=1,
                        end_line=6,
                        token_count=35,
                        content=v2_txt,
                        context_prefix="src/auth_gateway.py",
                        chunk_hash=c2.chunk_hash,
                        embedding_input_hash=c2.embedding_input_hash,
                        embedding_model=settings.ai_embedding_model,
                        embedding_model_revision=settings.ai_embedding_model_revision,
                        embedding_dim=settings.ai_embedding_dim,
                        chunker_version=settings.ai_chunker_version,
                        embedding=embedder.embed_document(
                            v2_txt, context_prefix="src/auth_gateway.py"
                        ),
                        metadata_json={"file_path": "src/auth_gateway.py"},
                    )
                )
                db.flush()

                snap_v1 = oske_repo.record_snapshot_with_manifest(
                    organization_id=org_id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    commit_sha="commit_v1",
                    tree_sha="tree_v1",
                    status=RepositorySnapshotStatus.COMPLETE,
                    expected_file_count=1,
                    manifest_entries=[
                        SnapshotManifestEntryInput(
                            document_id=d1.id,
                            document_version_id=v1.id,
                            file_path="src/legacy_hmac.py",
                            git_blob_sha="blob_v1",
                            language="python",
                        )
                    ],
                )
                snap_v2 = oske_repo.record_snapshot_with_manifest(
                    organization_id=org_id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    commit_sha="commit_v2",
                    tree_sha="tree_v2",
                    status=RepositorySnapshotStatus.COMPLETE,
                    expected_file_count=1,
                    manifest_entries=[
                        SnapshotManifestEntryInput(
                            document_id=d2.id,
                            document_version_id=v2.id,
                            file_path="src/auth_gateway.py",
                            git_blob_sha="blob_v2",
                            language="python",
                        )
                    ],
                )
                snap_inc = oske_repo.record_snapshot_with_manifest(
                    organization_id=org_id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    commit_sha="commit_v3_inc",
                    tree_sha="tree_v3_inc",
                    status=RepositorySnapshotStatus.INCOMPLETE,
                    expected_file_count=3,
                    manifest_entries=[],
                )

                # Seed OSKE entities & relationships on snap_v2
                now = datetime.now(UTC)
                run = CodeAnalysisRun(
                    organization_id=org_id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    snapshot_id=snap_v2.id,
                    parser_version="1.0",
                    grammar_fingerprint="gf_v1",
                    analysis_key=f"run-{uuid.uuid4().hex[:8]}",
                    status=CodeAnalysisStatus.COMPLETED.value,
                    files_total=1,
                    files_parsed=1,
                    entities_count=3,
                    relationships_count=3,
                    started_at=now,
                    completed_at=now,
                )
                db.add(run)
                db.flush()

                ent_class = CodeEntity(
                    organization_id=org_id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    snapshot_id=snap_v2.id,
                    analysis_run_id=run.id,
                    source_document_version_id=v2.id,
                    entity_type=CodeEntityType.CLASS.value,
                    name="AuthGateway",
                    qualified_name="src.auth_gateway.AuthGateway",
                    entity_fingerprint=uuid.uuid4().hex,
                    path="src/auth_gateway.py",
                    language="python",
                    start_line=1,
                    end_line=3,
                )
                db.add(ent_class)
                db.flush()

                ent_method = CodeEntity(
                    organization_id=org_id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    snapshot_id=snap_v2.id,
                    analysis_run_id=run.id,
                    parent_entity_id=ent_class.id,
                    source_document_version_id=v2.id,
                    entity_type=CodeEntityType.METHOD.value,
                    name="verify_session_token",
                    qualified_name="src.auth_gateway.AuthGateway.verify_session_token",
                    entity_fingerprint=uuid.uuid4().hex,
                    path="src/auth_gateway.py",
                    language="python",
                    start_line=2,
                    end_line=3,
                    signature="def verify_session_token(self, token: str) -> bool",
                )
                ent_helper = CodeEntity(
                    organization_id=org_id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    snapshot_id=snap_v2.id,
                    analysis_run_id=run.id,
                    source_document_version_id=v2.id,
                    entity_type=CodeEntityType.FUNCTION.value,
                    name="audit_helper",
                    qualified_name="src.auth_gateway.audit_helper",
                    entity_fingerprint=uuid.uuid4().hex,
                    path="src/auth_gateway.py",
                    language="python",
                    start_line=5,
                    end_line=6,
                )
                db.add_all([ent_method, ent_helper])
                db.flush()

                db.add_all(
                    [
                        CodeRelationship(
                            organization_id=org_id,
                            project_id=proj.id,
                            repository_id=repo.id,
                            snapshot_id=snap_v2.id,
                            analysis_run_id=run.id,
                            relationship_type=CodeRelationshipType.CALLS.value,
                            relationship_fingerprint=uuid.uuid4().hex,
                            source_entity_id=ent_method.id,
                            target_entity_id=ent_helper.id,
                            target_name="audit_helper",
                            source_path="src/auth_gateway.py",
                            start_line=3,
                            end_line=3,
                            resolution_status=RelationshipResolutionStatus.RESOLVED.value,
                            resolution_provenance=RelationshipProvenance.STATICALLY_RESOLVED.value,
                        ),
                        CodeRelationship(
                            organization_id=org_id,
                            project_id=proj.id,
                            repository_id=repo.id,
                            snapshot_id=snap_v2.id,
                            analysis_run_id=run.id,
                            relationship_type=CodeRelationshipType.CALLS.value,
                            relationship_fingerprint=uuid.uuid4().hex,
                            source_entity_id=ent_helper.id,
                            target_entity_id=None,
                            target_name="external_logger.audit",
                            source_path="src/auth_gateway.py",
                            start_line=6,
                            end_line=6,
                            resolution_status=RelationshipResolutionStatus.UNRESOLVED.value,
                            resolution_provenance=RelationshipProvenance.UNRESOLVED.value,
                        ),
                    ]
                )

                # Seed sibling project entity to test cross-project isolation
                other_snap = oske_repo.record_snapshot_with_manifest(
                    organization_id=org_id,
                    project_id=other_proj.id,
                    repository_id=other_repo.id,
                    commit_sha="sibling_commit",
                    tree_sha="sibling_tree",
                    status=RepositorySnapshotStatus.COMPLETE,
                    expected_file_count=0,
                    manifest_entries=[],
                )
                other_run = CodeAnalysisRun(
                    organization_id=org_id,
                    project_id=other_proj.id,
                    repository_id=other_repo.id,
                    snapshot_id=other_snap.id,
                    parser_version="1.0",
                    grammar_fingerprint="gf_v1",
                    analysis_key=f"sib-{uuid.uuid4().hex[:8]}",
                    status=CodeAnalysisStatus.COMPLETED.value,
                    started_at=now,
                    completed_at=now,
                )
                db.add(other_run)
                db.flush()
                other_ent = CodeEntity(
                    organization_id=org_id,
                    project_id=other_proj.id,
                    repository_id=other_repo.id,
                    snapshot_id=other_snap.id,
                    analysis_run_id=other_run.id,
                    entity_type=CodeEntityType.FUNCTION.value,
                    name="secret_sibling_fn",
                    qualified_name="secret_sibling_fn",
                    entity_fingerprint=uuid.uuid4().hex,
                    path="sibling.py",
                    language="python",
                    start_line=1,
                    end_line=2,
                )
                db.add(other_ent)

                # Seed completed & queued investigations
                comp_inv = Investigation(
                    organization_id=org_id,
                    project_id=proj.id,
                    repository_id=repo.id,
                    resolved_snapshot_id=snap_v2.id,
                    resolved_commit_sha="commit_v2",
                    created_by_user_id=user_id,
                    question="How does verify_session_token validate tokens?",
                    source_scope="code",
                    status=InvestigationStatus.COMPLETED.value,
                    report_json={
                        "executive_summary": "verify_session_token delegates to audit_helper."
                    },
                    final_report_md="# Report\n\n- Verified [E1].",
                    uncertainties_json=["No live client traces provided."],
                    warnings_json=[],
                    started_at=now,
                    completed_at=now,
                )
                queued_inv = Investigation(
                    organization_id=org_id,
                    project_id=proj.id,
                    created_by_user_id=user_id,
                    question="Pending check",
                    source_scope="all",
                    status=InvestigationStatus.QUEUED.value,
                )
                db.add_all([comp_inv, queued_inv])
                db.flush()

                db.add(
                    InvestigationEvidence(
                        organization_id=org_id,
                        project_id=proj.id,
                        investigation_id=comp_inv.id,
                        evidence_ref="E1",
                        document_id=d2.id,
                        document_version_id=v2.id,
                        repository_id=repo.id,
                        repository_snapshot_id=snap_v2.id,
                        file_path="src/auth_gateway.py",
                        source_type="repo_file",
                        language="python",
                        start_line=2,
                        end_line=3,
                        commit_sha="commit_v2",
                        git_blob_sha="blob_v2",
                        excerpt="def verify_session_token(self, token: str) -> bool:",
                        rrf_score=0.92,
                        retrieval_lanes_json=["lexical", "structural"],
                    )
                )
                db.add_all(
                    [
                        InvestigationFinding(
                            organization_id=org_id,
                            project_id=proj.id,
                            investigation_id=comp_inv.id,
                            finding_order=2,
                            title="Speculative timeout hypothesis",
                            finding_type="hypothesis",
                            support_status="unsupported",
                            severity="low",
                            confidence_score=0.2,
                            statement="No evidence of timeout.",
                            observed_facts_json=[],
                            inferred_explanations_json=["Unverified speculation"],
                            verification_notes="Rejected",
                            citations_json=[],
                        ),
                        InvestigationFinding(
                            organization_id=org_id,
                            project_id=proj.id,
                            investigation_id=comp_inv.id,
                            finding_order=1,
                            title="Token validation delegates to audit_helper",
                            finding_type="verified_finding",
                            support_status="supported",
                            severity="info",
                            confidence_score=0.95,
                            statement="verify_session_token calls audit_helper [E1].",
                            observed_facts_json=["Calls audit_helper at line 3."],
                            inferred_explanations_json=[],
                            verification_notes="Verified",
                            citations_json=[
                                {
                                    "evidence_ref": "E1",
                                    "file_path": "src/auth_gateway.py",
                                    "source_type": "repo_file",
                                    "start_line": 2,
                                    "end_line": 3,
                                    "commit_sha": "commit_v2",
                                    "repository_id": str(repo.id),
                                    "repository_snapshot_id": str(snap_v2.id),
                                    "relevance_note": "Direct method call",
                                }
                            ],
                        ),
                    ]
                )
                db.commit()
                proj_id = proj.id
                repo_id = repo.id
                snap_v1_id = snap_v1.id
                snap_v2_id = snap_v2.id
                snap_inc_id = snap_inc.id
                ent_method_id = ent_method.id
                other_ent_id = other_ent.id
                comp_inv_id = comp_inv.id
                queued_inv_id = queued_inv.id

            # Mint token via real REST endpoint
            tok_resp = client.post(
                f"/api/v1/organizations/{org_id}/projects/{proj_id}/mcp-tokens",
                json={"name": "E2E MCP Client", "expires_in_days": 30},
                headers={"X-CSRF-Token": csrf},
            )
            assert tok_resp.status_code == 201
            raw_token = tok_resp.json()["token"]

        async def _verify_tools() -> None:
            async with _mcp_client(
                session_factory=factory,
                settings=settings,
                token=raw_token,
            ) as session:
                # 1. Historical snapshot isolation via search_project_knowledge
                hist_res = await session.call_tool(
                    "search_project_knowledge",
                    {
                        "query": "legacy_hmac_check",
                        "repository_id": str(repo_id),
                        "snapshot_id": str(snap_v1_id),
                        "limit": 5,
                    },
                )
                assert hist_res.is_error is False
                hist_data = hist_res.structured_content
                assert hist_data is not None
                assert (
                    "UNTRUSTED_REPOSITORY_OR_DOCUMENT_CONTENT"
                    in hist_data["untrusted_content_notice"]
                )
                assert hist_data["results"][0]["file_path"] == "src/legacy_hmac.py"
                assert hist_data["results"][0]["commit_sha"] == "commit_v1"
                assert all(r["commit_sha"] == "commit_v1" for r in hist_data["results"])

                # Incomplete snapshot rejected cleanly
                inc_search = await session.call_tool(
                    "search_project_knowledge",
                    {
                        "query": "verify_session_token",
                        "repository_id": str(repo_id),
                        "snapshot_id": str(snap_inc_id),
                    },
                )
                assert inc_search.is_error is True

                # 2. Search code entities & inspect entity detail
                ent_search = await session.call_tool(
                    "search_code_entities",
                    {"query": "verify_session_token", "limit": 5},
                )
                assert ent_search.is_error is False
                ent_items = ent_search.structured_content["items"]
                assert len(ent_items) == 1
                assert ent_items[0]["id"] == str(ent_method_id)

                ent_detail = await session.call_tool(
                    "get_code_entity",
                    {"entity_id": str(ent_method_id)},
                )
                assert ent_detail.is_error is False
                det_data = ent_detail.structured_content
                assert det_data["snapshot_commit_sha"] == "commit_v2"
                assert det_data["ancestors"][0]["name"] == "AuthGateway"

                # Sibling project entity strictly denied
                cross_ent = await session.call_tool(
                    "get_code_entity",
                    {"entity_id": str(other_ent_id)},
                )
                assert cross_ent.is_error is True

                # 3. Relationships traversal depth=2 preserves resolved + unresolved edges
                rel_res = await session.call_tool(
                    "get_entity_relationships",
                    {"entity_id": str(ent_method_id), "direction": "outgoing", "depth": 2},
                )
                assert rel_res.is_error is False
                edges = rel_res.structured_content["relationships"]
                assert len(edges) == 2
                statuses = {
                    e["target_name"]: (
                        e["hop"],
                        e["resolution_status"],
                        e["resolution_provenance"],
                        e["target_entity"],
                    )
                    for e in edges
                }
                assert statuses["audit_helper"][0] == 1
                assert statuses["audit_helper"][1] == "resolved"
                assert statuses["audit_helper"][2] == "statically_resolved"
                assert statuses["external_logger.audit"][0] == 2
                assert statuses["external_logger.audit"][1] == "unresolved"
                assert statuses["external_logger.audit"][3] is None

                # 4. List repository snapshots distinguishes complete vs incomplete
                snap_res = await session.call_tool("list_repository_snapshots", {"limit": 20})
                assert snap_res.is_error is False
                snap_by_id = {s["id"]: s for s in snap_res.structured_content["items"]}
                assert snap_by_id[str(snap_v1_id)]["is_complete"] is True
                assert snap_by_id[str(snap_v2_id)]["is_complete"] is True
                assert snap_by_id[str(snap_inc_id)]["is_complete"] is False

                # 5. List investigations & retrieve sanitized report (supported first)
                inv_list = await session.call_tool("list_investigations", {"limit": 20})
                assert inv_list.is_error is False
                assert inv_list.structured_content["total"] == 2

                rep_res = await session.call_tool(
                    "get_investigation_report",
                    {"investigation_id": str(comp_inv_id)},
                )
                assert rep_res.is_error is False
                rep_data = rep_res.structured_content
                assert rep_data["findings"][0]["support_status"] == "supported"
                assert rep_data["evidence"][0]["commit_sha"] == "commit_v2"
                assert "reasoning_summary" not in rep_data

                # Queued investigation report refused cleanly
                q_rep = await session.call_tool(
                    "get_investigation_report",
                    {"investigation_id": str(queued_inv_id)},
                )
                assert q_rep.is_error is True

                # Revoking membership invalidates subsequent calls on this live session!
                with factory() as revoke_db:
                    mem = revoke_db.scalar(
                        select(Membership).where(
                            Membership.organization_id == org_id,
                            Membership.user_id == user_id,
                        )
                    )
                    assert mem is not None
                    revoke_db.delete(mem)
                    revoke_db.commit()

                denied_after = await session.call_tool("list_investigations", {"limit": 5})
                assert denied_after.is_error is True

        anyio.run(_verify_tools)
    finally:
        with factory() as cleanup:
            for oid in org_ids:
                org = cleanup.get(Organization, oid)
                if org is not None:
                    cleanup.delete(org)
            for uid in user_ids:
                usr = cleanup.get(User, uid)
                if usr is not None:
                    cleanup.delete(usr)
            cleanup.commit()
