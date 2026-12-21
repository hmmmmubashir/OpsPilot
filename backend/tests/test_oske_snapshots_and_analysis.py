"""PostgreSQL integration tests for OSKE snapshots, cross-file edges, and worker jobs."""

from __future__ import annotations

import base64
import uuid
from unittest.mock import patch

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from redis import Redis
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.integrations.github import GitHubAppClient
from app.models.document import DocumentStatus
from app.models.ingestion_job import IngestionJobStatus
from app.models.integration import Integration, IntegrationProvider, IntegrationStatus
from app.models.organization import Organization
from app.models.oske import (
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
from app.repositories.document_repository import DocumentRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput
from app.services.code_analysis_service import (
    CodeAnalysisExecutor,
    RetryableAnalysisTaskError,
    enqueue_auto_code_analysis_best_effort,
)
from app.services.github_token_service import GitHubTokenService
from app.services.repository_sync_service import RepositorySyncExecutor
from app.workers.celery_app import celery_app
from app.workers.ingestion_tasks import analyze_code_structure_task


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _rsa_pem() -> str:
    pk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return pk.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _oske_settings(priv_pem: str = "", **overrides: object) -> Settings:
    base = load_app_settings()
    update_map: dict[str, object] = {
        "app_env": "test",
        "log_level": "WARNING",
        "auth_rate_limit_enabled": False,
        "redis_db": 15,
        "celery_broker_db": 15,
        "github_app_id": "999111",
        "github_app_slug": "opspilot-oske-test",
        "github_app_client_id": "Iv1.osketest",
        "github_app_client_secret": "oske-secret",
        "github_app_private_key": priv_pem or _rsa_pem(),
        "oske_parser_version": "oske-ts-v1",
        "oske_auto_analyze_on_sync": True,
        "integration_encryption_key": "v1:"
        + base64.urlsafe_b64encode(b"opspilot-oske-test-key-32-bytes!").decode("ascii"),
    }
    update_map.update(overrides)
    return base.model_copy(update=update_map)


def test_multi_commit_snapshots_manifest_version_pinning_and_incomplete_guard(
    db_engine: Engine,
) -> None:
    """Verify commit manifests map unchanged files to earlier versions and omit deleted files."""
    factory = _session_factory(db_engine)
    rsa_pem = _rsa_pem()
    settings = _oske_settings(rsa_pem)
    redis_client = Redis(
        host=settings.redis_host, port=settings.redis_port, db=15, decode_responses=True
    )
    redis_client.flushdb()
    suffix = uuid.uuid4().hex[:8]

    with factory() as db:
        org = Organization(name=f"Snap Org {suffix}", slug=f"snap-org-{suffix}")
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name="Snap Proj", slug=f"snap-proj-{suffix}")
        db.add(proj)
        db.flush()
        integ = Integration(
            organization_id=org.id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=880_000 + int(suffix[:4], 16),
            external_account_id=780_000 + int(suffix[:4], 16),
            external_account_login=f"snap-{suffix}",
            external_account_type="Organization",
            repository_selection="all",
            status=IntegrationStatus.ACTIVE.value,
        )
        db.add(integ)
        db.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=proj.id,
            integration_id=integ.id,
            github_repo_id=400_000 + int(suffix[:4], 16),
            owner_name="acme",
            repo_name="oske-repo",
            full_name="acme/oske-repo",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/oske-repo",
            index_status=RepositoryIndexStatus.PENDING.value,
        )
        db.add(repo)
        db.commit()
        org_id, proj_id, repo_id = org.id, proj.id, repo.id

    state = {"commit": "commit_1"}
    blobs = {
        "blob_a1": "def a() -> int:\n    return 1\n",
        "blob_b1": "def b() -> int:\n    return 2\n",
        "blob_old": "def legacy(): pass\n",
        "blob_a2": "from b import b\ndef a() -> int:\n    return b()\n",
    }

    def _handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/access_tokens"):
            return httpx.Response(
                201,
                json={"token": "ghs_cached_token_snap", "expires_at": "2099-01-01T00:00:00Z"},
            )
        if path.endswith("/branches/main"):
            if state["commit"] == "commit_1":
                return httpx.Response(
                    200,
                    json={"commit": {"sha": "commit_1", "commit": {"tree": {"sha": "tree_1"}}}},
                )
            if state["commit"] == "commit_2":
                return httpx.Response(
                    200,
                    json={"commit": {"sha": "commit_2", "commit": {"tree": {"sha": "tree_2"}}}},
                )
            return httpx.Response(
                200,
                json={"commit": {"sha": "commit_fail", "commit": {"tree": {"sha": "tree_fail"}}}},
            )
        if "/git/trees/" in path:
            tree_sha = path.rsplit("/", 1)[-1]
            if tree_sha == "tree_1":
                return httpx.Response(
                    200,
                    json={
                        "sha": "tree_1",
                        "truncated": False,
                        "tree": [
                            {
                                "path": "a.py",
                                "type": "blob",
                                "sha": "blob_a1",
                                "size": len(blobs["blob_a1"].encode("utf-8")),
                            },
                            {
                                "path": "b.py",
                                "type": "blob",
                                "sha": "blob_b1",
                                "size": len(blobs["blob_b1"].encode("utf-8")),
                            },
                            {
                                "path": "old.py",
                                "type": "blob",
                                "sha": "blob_old",
                                "size": len(blobs["blob_old"].encode("utf-8")),
                            },
                        ],
                    },
                )
            if tree_sha == "tree_2":
                return httpx.Response(
                    200,
                    json={
                        "sha": "tree_2",
                        "truncated": False,
                        "tree": [
                            {
                                "path": "a.py",
                                "type": "blob",
                                "sha": "blob_a2",
                                "size": len(blobs["blob_a2"].encode("utf-8")),
                            },
                            {
                                "path": "b.py",
                                "type": "blob",
                                "sha": "blob_b1",
                                "size": len(blobs["blob_b1"].encode("utf-8")),
                            },
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "sha": "tree_fail",
                    "truncated": False,
                    "tree": [
                        {"path": "broken.py", "type": "blob", "sha": "blob_missing", "size": 20}
                    ],
                },
            )
        if "/git/blobs/" in path:
            sha = path.rsplit("/", 1)[-1]
            if sha in blobs:
                return httpx.Response(
                    200,
                    json={
                        "encoding": "base64",
                        "content": _b64(blobs[sha]),
                        "size": len(blobs[sha].encode("utf-8")),
                    },
                )
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(404)

    gh_client = GitHubAppClient(settings=settings, transport=httpx.MockTransport(_handler))
    token_svc = GitHubTokenService(
        settings=settings,
        github_client=gh_client,
        redis_client=redis_client,
    )
    sync_exec = RepositorySyncExecutor(
        session_factory=factory,
        settings=settings,
        github_client=gh_client,
        token_service=token_svc,
    )

    try:
        # Commit 1 sync -> Snapshot 1 COMPLETE
        with factory() as db:
            j1 = IngestionJobRepository(db).create_repo_sync_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                idempotency_key=f"s1-{suffix}",
            )
            db.commit()
            j1_id = j1.id
        res1 = sync_exec.execute_sync_job(org_id, j1_id, queued_via_celery=False)
        assert res1.outcome == IngestionJobStatus.COMPLETED.value
        assert res1.snapshot_id is not None and res1.snapshot_status == "complete"
        snap1_id = res1.snapshot_id

        with factory() as db:
            manifest1 = OSKERepository(db).list_snapshot_manifest_with_versions(org_id, snap1_id)
            m1_by_path = {mf.file_path: ver for mf, ver in manifest1}
            assert set(m1_by_path) == {"a.py", "b.py", "old.py"}
            b1_ver_id = m1_by_path["b.py"].id
            a1_ver_id = m1_by_path["a.py"].id

        # Commit 2 sync: a.py modified, b.py unchanged (reuses b1_ver_id), old.py deleted
        state["commit"] = "commit_2"
        with factory() as db:
            j2 = IngestionJobRepository(db).create_repo_sync_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                idempotency_key=f"s2-{suffix}",
            )
            db.commit()
            j2_id = j2.id
        res2 = sync_exec.execute_sync_job(org_id, j2_id, queued_via_celery=False)
        assert res2.outcome == IngestionJobStatus.COMPLETED.value
        assert res2.snapshot_id is not None and res2.snapshot_id != snap1_id
        snap2_id = res2.snapshot_id

        with factory() as db:
            manifest2 = OSKERepository(db).list_snapshot_manifest_with_versions(org_id, snap2_id)
            m2_by_path = {mf.file_path: ver for mf, ver in manifest2}
            assert set(m2_by_path) == {"a.py", "b.py"}
            assert "old.py" not in m2_by_path
            assert m2_by_path["b.py"].id == b1_ver_id
            assert m2_by_path["a.py"].id != a1_ver_id

            # Historical Snapshot 1 remains intact
            manifest1_again = OSKERepository(db).list_snapshot_manifest_with_versions(
                org_id, snap1_id
            )
            assert {mf.file_path for mf, _ in manifest1_again} == {"a.py", "b.py", "old.py"}

        # Commit 3 sync with failing blob -> INCOMPLETE snapshot never triggers auto analysis
        state["commit"] = "commit_fail"
        with factory() as db:
            j3 = IngestionJobRepository(db).create_repo_sync_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                idempotency_key=f"s3-{suffix}",
            )
            db.commit()
            j3_id = j3.id
        res3 = sync_exec.execute_sync_job(org_id, j3_id, queued_via_celery=False)
        assert res3.outcome == IngestionJobStatus.FAILED.value
        assert (
            res3.snapshot_id is not None
            and res3.snapshot_status == RepositorySnapshotStatus.INCOMPLETE.value
        )
        assert (
            enqueue_auto_code_analysis_best_effort(
                factory,
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                snapshot_id=res3.snapshot_id,
                settings=settings,
            )
            is None
        )
    finally:
        redis_client.flushdb()
        redis_client.close()
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_oske_analysis_resolution_provenance_idempotency_and_parser_upgrades(
    db_engine: Engine,
) -> None:
    """Verify full hierarchy, static vs heuristic vs ambiguous vs unresolved edges, & runs."""
    factory = _session_factory(db_engine)
    settings_v1 = _oske_settings(oske_parser_version="oske-ts-v1")
    settings_v2 = _oske_settings(oske_parser_version="oske-ts-v2")
    suffix = uuid.uuid4().hex[:8]

    with factory() as db:
        org = Organization(name=f"OSKE Org {suffix}", slug=f"oske-org-{suffix}")
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name="OSKE Proj", slug=f"oske-proj-{suffix}")
        db.add(proj)
        db.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=proj.id,
            integration_id=None,
            github_repo_id=555_000 + int(suffix[:4], 16),
            owner_name="acme",
            repo_name="platform",
            full_name="acme/platform",
            default_branch="main",
            is_private=False,
            html_url="https://github.com/acme/platform",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add(repo)
        db.flush()

        doc_repo = DocumentRepository(db)
        files_spec = [
            (
                "src/auth/tokens.py",
                "python",
                "def verify_token(tok: str) -> bool:\n    return bool(tok)\n",
            ),
            (
                "src/auth/service.py",
                "python",
                "import external_pkg\nfrom src.auth.tokens import verify_token\n\n"
                "def helper() -> int:\n    return 1\n\n"
                "def authenticate(tok: str) -> bool:\n    helper()\n    return verify_token(tok)\n",
            ),
            (
                "java/src/Contracts.java",
                "java",
                "package com.acme;\npublic interface Contracts { void run(String s); }\n",
            ),
            (
                "java/src/Worker.java",
                "java",
                "package com.acme;\nimport java.util.UUID;\n"
                "public class Worker implements Contracts {\n"
                "    public void run(String s) { this.execute(s); }\n"
                "    public void execute(String s) {}\n"
                "    public void execute(int n) {}\n"
                "}\n",
            ),
            (
                "web/utils.ts",
                "typescript",
                "export const ping = (): string => 'pong';\n",
            ),
            (
                "web/App.tsx",
                "tsx",
                "import { ping } from './utils';\nexport const App = () => ping();\n",
            ),
        ]

        manifest_inputs: list[SnapshotManifestEntryInput] = []
        for fpath, lang, content in files_spec:
            doc = doc_repo.upsert_repo_file(
                organization_id=org.id,
                project_id=proj.id,
                repository_id=repo.id,
                file_path=fpath,
                title=fpath.rsplit("/", 1)[-1],
                mime_type="text/plain",
                language=lang,
                commit_sha="c111",
                status=DocumentStatus.EXTRACTED,
            )
            ver = doc_repo.add_new_version(
                organization_id=org.id,
                project_id=proj.id,
                document_id=doc.id,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                content_text=content,
                size_bytes=len(content.encode("utf-8")),
                line_count=len(content.splitlines()),
                git_blob_sha=f"blob_{uuid.uuid4().hex[:8]}",
                commit_sha="c111",
            )
            manifest_inputs.append(
                SnapshotManifestEntryInput(
                    document_id=doc.id,
                    document_version_id=ver.id,
                    file_path=fpath,
                    git_blob_sha=ver.git_blob_sha,
                    language=lang,
                )
            )

        snapshot = OSKERepository(db).record_snapshot_with_manifest(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            commit_sha="c111",
            tree_sha="t111",
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=len(manifest_inputs),
            manifest_entries=manifest_inputs,
        )
        job1 = IngestionJobRepository(db).create_code_analysis_job(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            snapshot_id=snapshot.id,
            target_commit_sha="c111",
        )
        db.commit()
        org_id, proj_id, repo_id, snap_id, job1_id = (
            org.id,
            proj.id,
            repo.id,
            snapshot.id,
            job1.id,
        )

    try:
        exec_v1 = CodeAnalysisExecutor(session_factory=factory, settings=settings_v1)
        res1 = exec_v1.execute_analysis_job(org_id, job1_id, queued_via_celery=False)
        assert res1.outcome == IngestionJobStatus.COMPLETED.value
        assert res1.files_parsed == 6
        assert res1.entities_count >= 15
        assert res1.relationships_count >= 8
        run1_id = res1.analysis_run_id
        assert run1_id is not None

        with factory() as db:
            entities = list(
                db.scalars(select(CodeEntity).where(CodeEntity.analysis_run_id == run1_id)).all()
            )
            rels = list(
                db.scalars(
                    select(CodeRelationship).where(CodeRelationship.analysis_run_id == run1_id)
                ).all()
            )
            # Check structural hierarchy Root -> Directory -> File -> Class/Function
            assert any(
                e.entity_type == CodeEntityType.REPOSITORY.value and e.parent_entity_id is None
                for e in entities
            )
            assert any(
                e.entity_type == CodeEntityType.DIRECTORY.value and e.path == "src/auth"
                for e in entities
            )
            assert any(
                e.entity_type == CodeEntityType.FILE.value and e.path == "src/auth/service.py"
                for e in entities
            )

            # Python local call + imported call statically resolved
            auth_calls = [
                r
                for r in rels
                if r.relationship_type == CodeRelationshipType.CALLS.value
                and r.source_path == "src/auth/service.py"
            ]
            assert any(
                r.target_name == "helper"
                and r.resolution_provenance == RelationshipProvenance.STATICALLY_RESOLVED.value
                and r.target_entity_id is not None
                for r in auth_calls
            )
            assert any(
                r.target_name == "verify_token"
                and r.resolution_provenance == RelationshipProvenance.STATICALLY_RESOLVED.value
                and r.target_entity_id is not None
                for r in auth_calls
            )

            # External Python import stays unresolved with preserved target_name
            ext_imps = [
                r
                for r in rels
                if r.relationship_type == CodeRelationshipType.IMPORTS.value
                and r.target_name == "external_pkg"
            ]
            assert len(ext_imps) == 1
            assert ext_imps[0].resolution_status == RelationshipResolutionStatus.UNRESOLVED.value
            assert ext_imps[0].target_entity_id is None

            # Java overloaded `this.execute(s)` preserves ambiguity (`target_entity_id=None`)
            java_calls = [
                r
                for r in rels
                if r.relationship_type == CodeRelationshipType.CALLS.value
                and r.source_path == "java/src/Worker.java"
            ]
            assert any(
                r.target_name == "this.execute"
                and r.resolution_status == RelationshipResolutionStatus.AMBIGUOUS.value
                and r.target_entity_id is None
                for r in java_calls
            )

            # Java IMPLEMENTS statically resolved to Contracts
            java_impls = [
                r
                for r in rels
                if r.relationship_type == CodeRelationshipType.IMPLEMENTS.value
                and r.target_name == "Contracts"
            ]
            assert len(java_impls) == 1 and java_impls[0].target_entity_id is not None

            # TSX relative import + call statically resolved to web/utils.ts
            tsx_imps = [
                r
                for r in rels
                if r.relationship_type == CodeRelationshipType.IMPORTS.value
                and r.source_path == "web/App.tsx"
            ]
            assert (
                len(tsx_imps) == 1
                and tsx_imps[0].resolution_status == RelationshipResolutionStatus.RESOLVED.value
            )

            # Recursive CTE lineage verification
            ping_ent = next(e for e in entities if e.name == "ping" and e.path == "web/utils.ts")
            ancestors = OSKERepository(db).get_entity_ancestors(org_id, run1_id, ping_ent.id)
            assert [a.entity_type for a in ancestors][0] == CodeEntityType.REPOSITORY.value
            assert ancestors[-1].entity_type == CodeEntityType.MODULE.value

        # Idempotent non-forced run reuses existing run1_id without duplicating entities
        with factory() as db:
            job_idem = IngestionJobRepository(db).create_code_analysis_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                snapshot_id=snap_id,
                force_rebuild=False,
            )
            db.commit()
            job_idem_id = job_idem.id
        res_idem = exec_v1.execute_analysis_job(org_id, job_idem_id, queued_via_celery=False)
        assert res_idem.analysis_run_id == run1_id

        # Upgrading parser version creates a NEW separate CodeAnalysisRun generation
        with factory() as db:
            job_v2 = IngestionJobRepository(db).create_code_analysis_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                snapshot_id=snap_id,
                force_rebuild=False,
            )
            db.commit()
            job_v2_id = job_v2.id
        exec_v2 = CodeAnalysisExecutor(session_factory=factory, settings=settings_v2)
        res_v2 = exec_v2.execute_analysis_job(org_id, job_v2_id, queued_via_celery=False)
        assert res_v2.analysis_run_id is not None and res_v2.analysis_run_id != run1_id
        with factory() as db:
            runs, total_runs = OSKERepository(db).list_runs(org_id, proj_id, repo_id)
            assert total_runs == 2
            assert {r.parser_version for r in runs} == {"oske-ts-v1", "oske-ts-v2"}
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_oske_transient_db_retry_and_celery_eager_analysis(db_engine: Engine) -> None:
    """Verify transient SQLAlchemy retry scheduling, duplicate suppression, and Celery task run."""
    factory = _session_factory(db_engine)
    settings = _oske_settings(oske_parser_version="oske-ts-v1")
    suffix = uuid.uuid4().hex[:8]

    with factory() as db:
        org = Organization(name=f"Retry Org {suffix}", slug=f"retry-org-{suffix}")
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name="Retry Proj", slug=f"retry-proj-{suffix}")
        db.add(proj)
        db.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=proj.id,
            integration_id=None,
            github_repo_id=777_000 + int(suffix[:4], 16),
            owner_name="acme",
            repo_name="retry-repo",
            full_name="acme/retry-repo",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/retry-repo",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add(repo)
        db.flush()
        doc_repo = DocumentRepository(db)
        doc = doc_repo.upsert_repo_file(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            file_path="app.py",
            title="app.py",
            language="python",
            mime_type="text/x-python",
            commit_sha="cret1",
            status=DocumentStatus.EXTRACTED,
        )
        ver = doc_repo.add_new_version(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="def ping() -> int:\n    return 42\n",
            size_bytes=30,
            line_count=2,
            git_blob_sha=f"blob_{uuid.uuid4().hex[:8]}",
            commit_sha="cret1",
        )
        snap = OSKERepository(db).record_snapshot_with_manifest(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            commit_sha="cret1",
            tree_sha="tret1",
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=1,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=doc.id,
                    document_version_id=ver.id,
                    file_path="app.py",
                    git_blob_sha=ver.git_blob_sha,
                    language="python",
                )
            ],
        )
        db.commit()
        org_id, proj_id, repo_id, snap_id = org.id, proj.id, repo.id, snap.id

    prev_eager = celery_app.conf.task_always_eager
    try:
        # Enqueue auto-analysis once; calling again returns the same active job (no duplicate).
        first_job = enqueue_auto_code_analysis_best_effort(
            factory,
            organization_id=org_id,
            project_id=proj_id,
            repository_id=repo_id,
            snapshot_id=snap_id,
            settings=settings,
        )
        assert first_job is not None
        dup_job = enqueue_auto_code_analysis_best_effort(
            factory,
            organization_id=org_id,
            project_id=proj_id,
            repository_id=repo_id,
            snapshot_id=snap_id,
            settings=settings,
        )
        assert dup_job is not None and dup_job == first_job

        # Simulate transient DB error during graph persistence -> RetryableAnalysisTaskError.
        executor = CodeAnalysisExecutor(session_factory=factory, settings=settings)
        with (
            patch.object(
                OSKERepository,
                "persist_entities_and_relationships",
                side_effect=OperationalError("INSERT", {}, Exception("transient db")),
            ),
            pytest.raises(RetryableAnalysisTaskError),
        ):
            executor.execute_analysis_job(org_id, first_job, queued_via_celery=True)

        with factory() as db:
            retried = IngestionJobRepository(db).get_by_id(org_id, first_job)
            assert retried is not None
            assert retried.status == IngestionJobStatus.QUEUED.value
            assert retried.attempt_count == 1
            assert retried.error_code == "database_temporarily_unavailable"

        # Execute eagerly via Celery task -> completes cleanly on retry attempt.
        celery_app.conf.task_always_eager = True
        with (
            patch("app.workers.ingestion_tasks.get_settings", return_value=settings),
            patch("app.workers.ingestion_tasks.get_session_factory", return_value=factory),
        ):
            eager_res = analyze_code_structure_task.apply(
                kwargs={"organization_id": str(org_id), "job_id": str(first_job)}
            ).get()
        assert eager_res["outcome"] == "completed"
        assert eager_res["files_parsed"] == 1
        assert int(str(eager_res["entities_count"])) >= 3
    finally:
        celery_app.conf.task_always_eager = prev_eager
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()
