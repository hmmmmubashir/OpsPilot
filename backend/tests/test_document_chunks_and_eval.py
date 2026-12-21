"""PostgreSQL pgvector schema, composite-FK tenancy, and evaluation metric tests."""

from __future__ import annotations

import math
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.evaluation import (
    DEFAULT_EMBEDDING_COMPARISON_BASELINE,
    BenchmarkCase,
    BenchmarkDataset,
    BenchmarkLineSpan,
    RetrievalCandidateHit,
    aggregate_retrieval_metrics,
    compute_line_overlap_ratio,
    compute_ndcg_at_k,
    compute_precision_at_k,
    compute_recall_at_k,
    compute_reciprocal_rank,
    evaluate_retrieval_case,
)
from app.ai.rag import (
    DeterministicTestEmbeddingProvider,
    build_document_embedding_input,
)
from app.models.document import (
    Document,
    DocumentSourceType,
    DocumentStatus,
    DocumentVersion,
)
from app.models.document_chunk import DocumentChunk, DocumentChunkKind
from app.models.ingestion_job import IngestionJob, IngestionJobType
from app.models.organization import Organization
from app.models.project import Project


def _create_tenant_document_version(
    db_session: Session,
    *,
    slug_suffix: str,
    file_path: str = "backend/app/core/security.py",
) -> tuple[Organization, Project, Document, DocumentVersion]:
    org = Organization(name=f"Org {slug_suffix}", slug=f"org-{slug_suffix}")
    db_session.add(org)
    db_session.flush()

    project = Project(
        organization_id=org.id,
        name=f"Project {slug_suffix}",
        slug=f"proj-{slug_suffix}",
    )
    db_session.add(project)
    db_session.flush()

    doc = Document(
        organization_id=org.id,
        project_id=project.id,
        repository_id=None,
        source_type=DocumentSourceType.UPLOADED_DOC.value,
        title="Security Architecture Notes",
        file_path=file_path,
        mime_type="text/markdown",
        language="markdown",
        raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        raw_file_size_bytes=128,
        raw_storage_key=f"org/{org.id}/projects/{project.id}/uploads/{uuid.uuid4()}.bin",
        status=DocumentStatus.EXTRACTED.value,
    )
    db_session.add(doc)
    db_session.flush()

    content = "# JWT Authentication\nVerify short-lived JWT issuer, audience, and expiration."
    version = DocumentVersion(
        organization_id=org.id,
        project_id=project.id,
        document_id=doc.id,
        version_number=1,
        content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        size_bytes=len(content.encode("utf-8")),
        line_count=2,
        content_text=content,
        is_current=True,
    )
    db_session.add(version)
    db_session.flush()
    return org, project, doc, version


def test_document_chunk_pgvector_storage_search_tsv_and_version_uniqueness(
    db_session: Session,
) -> None:
    org, project, doc, version = _create_tenant_document_version(db_session, slug_suffix="chunks-1")
    embedder = DeterministicTestEmbeddingProvider()

    content = "def verify_access_token(token: str) -> dict:\n    return jwt.decode(token)"
    context_prefix = "File: backend/app/core/security.py | Scope: verify_access_token"
    canonical = build_document_embedding_input(content, context_prefix=context_prefix)
    vec = embedder.embed_document(content, context_prefix=context_prefix)

    chunk = DocumentChunk(
        organization_id=org.id,
        project_id=project.id,
        document_id=doc.id,
        document_version_id=version.id,
        chunk_index=0,
        chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
        section_path="security.py > verify_access_token",
        language="python",
        start_line=10,
        end_line=12,
        token_count=16,
        content=content,
        context_prefix=context_prefix,
        chunk_hash=canonical.chunk_hash,
        embedding_input_hash=canonical.embedding_input_hash,
        embedding_model="nomic-embed-text:v1.5",
        embedding_model_revision="v1.5",
        embedding_dim=768,
        chunker_version="v1",
        embedding=vec,
        metadata_json={"page": 1, "symbol_hint": "verify_access_token"},
    )
    db_session.add(chunk)
    db_session.flush()
    db_session.refresh(chunk)

    assert chunk.search_tsv is not None
    assert "verify" in chunk.search_tsv
    assert "access" in chunk.search_tsv
    assert "token" in chunk.search_tsv

    fts_hit = db_session.scalar(
        select(DocumentChunk.id).where(
            DocumentChunk.organization_id == org.id,
            DocumentChunk.project_id == project.id,
            DocumentChunk.search_tsv.op("@@")(
                func.websearch_to_tsquery("simple", "verify_access_token")
            ),
        )
    )
    assert fts_hit == chunk.id
    assert len(chunk.embedding) == 768

    # Query via pgvector cosine distance strictly scoped to tenant & model revision
    query_vec = embedder.embed_query("verify_access_token jwt decode")
    distance_expr = DocumentChunk.embedding.cosine_distance(query_vec)
    rows = db_session.execute(
        select(DocumentChunk.id, distance_expr)
        .where(
            DocumentChunk.organization_id == org.id,
            DocumentChunk.project_id == project.id,
            DocumentChunk.embedding_model == "nomic-embed-text:v1.5",
            DocumentChunk.embedding_model_revision == "v1.5",
            DocumentChunk.chunker_version == "v1",
        )
        .order_by(distance_expr.asc())
        .limit(5)
    ).all()
    assert len(rows) == 1
    assert rows[0][0] == chunk.id
    assert rows[0][1] < 0.7

    # Duplicate chunk_index for identical version + model + revision + chunker_version rejected
    with db_session.begin_nested():
        dup = DocumentChunk(
            organization_id=org.id,
            project_id=project.id,
            document_id=doc.id,
            document_version_id=version.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
            start_line=10,
            end_line=12,
            token_count=16,
            content=content,
            chunk_hash=canonical.chunk_hash,
            embedding_input_hash=canonical.embedding_input_hash,
            embedding_model="nomic-embed-text:v1.5",
            embedding_model_revision="v1.5",
            embedding_dim=768,
            chunker_version="v1",
            embedding=vec,
        )
        db_session.add(dup)
        with pytest.raises(IntegrityError):
            db_session.flush()

    # Different model revision or chunker_version does NOT collide with v1/v1.5 chunks
    rev_upgrade = DocumentChunk(
        organization_id=org.id,
        project_id=project.id,
        document_id=doc.id,
        document_version_id=version.id,
        chunk_index=0,
        chunk_kind=DocumentChunkKind.CODE_SYMBOL.value,
        start_line=10,
        end_line=12,
        token_count=16,
        content=content,
        chunk_hash=canonical.chunk_hash,
        embedding_input_hash=canonical.embedding_input_hash,
        embedding_model="nomic-embed-text:v1.5",
        embedding_model_revision="v1.6",
        embedding_dim=768,
        chunker_version="v2",
        embedding=vec,
    )
    db_session.add(rev_upgrade)
    db_session.flush()


def test_document_chunk_rejects_cross_tenant_fks_and_invalid_constraints(
    db_session: Session,
) -> None:
    org_a, proj_a, doc_a, ver_a = _create_tenant_document_version(
        db_session, slug_suffix="tenant-a"
    )
    org_b, proj_b, _, _ = _create_tenant_document_version(db_session, slug_suffix="tenant-b")
    embedder = DeterministicTestEmbeddingProvider()
    vec = embedder.embed_document("cross-tenant test")

    # Cross-tenant mismatch: Org B claiming Org A's project/document/version fails composite FK
    with db_session.begin_nested():
        bad_tenant_chunk = DocumentChunk(
            organization_id=org_b.id,
            project_id=proj_a.id,
            document_id=doc_a.id,
            document_version_id=ver_a.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.TEXT_WINDOW.value,
            start_line=1,
            end_line=2,
            token_count=4,
            content="bad cross tenant",
            chunk_hash="a" * 64,
            embedding_input_hash="b" * 64,
            embedding_model="nomic-embed-text:v1.5",
            embedding_model_revision="v1.5",
            embedding_dim=768,
            chunker_version="v1",
            embedding=vec,
        )
        db_session.add(bad_tenant_chunk)
        with pytest.raises(IntegrityError):
            db_session.flush()

    # Cross-tenant project mismatch under Org A claiming Org B's project_id fails composite FK
    with db_session.begin_nested():
        bad_proj_chunk = DocumentChunk(
            organization_id=org_a.id,
            project_id=proj_b.id,
            document_id=doc_a.id,
            document_version_id=ver_a.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.TEXT_WINDOW.value,
            start_line=1,
            end_line=2,
            token_count=4,
            content="bad project ref",
            chunk_hash="a" * 64,
            embedding_input_hash="b" * 64,
            embedding_model="nomic-embed-text:v1.5",
            embedding_model_revision="v1.5",
            embedding_dim=768,
            chunker_version="v1",
            embedding=vec,
        )
        db_session.add(bad_proj_chunk)
        with pytest.raises(IntegrityError):
            db_session.flush()

    # Invalid line range check constraint (`end_line >= start_line`)
    with db_session.begin_nested():
        bad_lines = DocumentChunk(
            organization_id=org_a.id,
            project_id=proj_a.id,
            document_id=doc_a.id,
            document_version_id=ver_a.id,
            chunk_index=0,
            chunk_kind=DocumentChunkKind.DOC_SECTION.value,
            start_line=25,
            end_line=10,
            token_count=4,
            content="inverted lines",
            chunk_hash="a" * 64,
            embedding_input_hash="b" * 64,
            embedding_model="nomic-embed-text:v1.5",
            embedding_model_revision="v1.5",
            embedding_dim=768,
            chunker_version="v1",
            embedding=vec,
        )
        db_session.add(bad_lines)
        with pytest.raises(IntegrityError):
            db_session.flush()


def test_knowledge_index_job_type_and_cascade_deletion(db_session: Session) -> None:
    org, project, doc, version = _create_tenant_document_version(db_session, slug_suffix="job-idx")
    embedder = DeterministicTestEmbeddingProvider()
    vec = embedder.embed_document("indexed text")

    chunk = DocumentChunk(
        organization_id=org.id,
        project_id=project.id,
        document_id=doc.id,
        document_version_id=version.id,
        chunk_index=0,
        chunk_kind=DocumentChunkKind.DOC_SECTION.value,
        start_line=1,
        end_line=3,
        token_count=2,
        content="indexed text",
        chunk_hash="c" * 64,
        embedding_input_hash="d" * 64,
        embedding_model="nomic-embed-text:v1.5",
        embedding_model_revision="v1.5",
        embedding_dim=768,
        chunker_version="v1",
        embedding=vec,
    )
    db_session.add(chunk)

    project_job = IngestionJob(
        organization_id=org.id,
        project_id=project.id,
        job_type=IngestionJobType.KNOWLEDGE_INDEX.value,
        idempotency_key=f"knowledge-index:{project.id}:1",
    )
    db_session.add(project_job)
    db_session.flush()

    assert project_job.id is not None

    # Deleting DocumentVersion cleanly cascades its DocumentChunk rows
    db_session.delete(version)
    db_session.flush()
    remaining = db_session.scalar(
        select(DocumentChunk.id).where(DocumentChunk.document_version_id == version.id)
    )
    assert remaining is None


def test_evaluation_dataset_schemas_and_deterministic_metrics() -> None:
    dataset = BenchmarkDataset(
        dataset_name="opspilot-core-baseline",
        version="1.0",
        repository_hint="opspilot",
        cases=[
            BenchmarkCase(
                case_id="c1",
                query="Why does login fail when refresh token is reused?",
                expected_file_paths=["backend/app/services/auth_service.py"],
                expected_entities=["AuthService.refresh"],
                expected_line_spans=[
                    BenchmarkLineSpan(
                        file_path="backend/app/services/auth_service.py",
                        start_line=100,
                        end_line=120,
                    )
                ],
                expected_facts=["Refresh token reuse revokes the entire token family."],
            ),
            BenchmarkCase(
                case_id="c2-abstain",
                query="What Stripe webhook signing secret does OpsPilot use?",
                should_abstain=True,
                notes="Negative question verifying abstention on ungrounded billing feature.",
            ),
        ],
    )
    assert len(dataset.cases) == 2
    assert [c.model_name for c in DEFAULT_EMBEDDING_COMPARISON_BASELINE] == [
        "nomic-embed-text:v1.5",
        "jina-embeddings-v2-base-code",
    ]

    retrieved = ["other.py", "backend/app/services/auth_service.py", "docs/auth.md"]
    expected = ["backend/app/services/auth_service.py"]

    assert math.isclose(compute_recall_at_k(retrieved, expected, k=3), 1.0)
    assert math.isclose(compute_precision_at_k(retrieved, expected, k=3), 1.0 / 3.0)
    assert math.isclose(compute_reciprocal_rank(retrieved, expected, k=3), 0.5)
    assert math.isclose(
        compute_ndcg_at_k(retrieved, expected, k=3),
        1.0 / math.log2(3),
        rel_tol=1e-6,
    )

    hits = [
        RetrievalCandidateHit(
            file_path="backend/app/services/auth_service.py",
            start_line=110,
            end_line=130,
        )
    ]
    # Overlap 110..120 = 11 lines out of 100..120 = 21 lines
    assert math.isclose(
        compute_line_overlap_ratio(hits, dataset.cases[0].expected_line_spans),
        11.0 / 21.0,
        rel_tol=1e-6,
    )

    m1 = evaluate_retrieval_case(dataset.cases[0], hits, k=5)
    m2 = evaluate_retrieval_case(dataset.cases[1], [], k=5)
    summary = aggregate_retrieval_metrics(
        dataset_name=dataset.dataset_name,
        strategy="hybrid",
        embedding_model="nomic-embed-text:v1.5",
        embedding_model_revision="v1.5",
        k=5,
        case_metrics=[m1, m2],
    )
    assert summary.case_count == 2
    assert math.isclose(summary.mrr, 1.0)
    assert math.isclose(summary.mean_recall_at_k, 1.0)
