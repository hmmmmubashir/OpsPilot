"""Unit tests for Reciprocal Rank Fusion, evidence provenance, and query tokenization."""

from __future__ import annotations

import uuid

import httpx
import pytest

from app.ai.rag.embeddings import (
    DeterministicTestEmbeddingProvider,
    EmbeddingValidationError,
    OllamaEmbeddingProvider,
)
from app.ai.retrieval.evidence import EvidenceBuilder
from app.ai.retrieval.fusion import ReciprocalRankFusion
from app.ai.retrieval.lexical import extract_identifier_terms, extract_safe_lexemes
from app.ai.retrieval.models import (
    ChunkRowSnapshot,
    EligibleVersionContext,
    LaneCandidate,
    LaneResult,
    LaneStatus,
    ResolvedRetrievalScope,
)


def _chunk(
    *,
    chunk_id: uuid.UUID | None = None,
    doc_id: uuid.UUID | None = None,
    ver_id: uuid.UUID | None = None,
    idx: int = 0,
    start_line: int = 1,
    end_line: int = 10,
    content: str = "def fn(): pass",
) -> ChunkRowSnapshot:
    return ChunkRowSnapshot(
        id=chunk_id or uuid.uuid4(),
        organization_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        document_id=doc_id or uuid.uuid4(),
        document_version_id=ver_id or uuid.uuid4(),
        chunk_index=idx,
        chunk_kind="code_symbol",
        section_path="fn",
        language="python",
        start_line=start_line,
        end_line=end_line,
        token_count=8,
        content=content,
        metadata_json={"paragraph_index": 2} if start_line == 1 else {},
        embedding_model="nomic-embed-text:v1.5",
        embedding_model_revision="v1.5",
        chunker_version="v1",
    )


def test_rrf_combines_three_lanes_deduplicates_and_breaks_ties_deterministically() -> None:
    c_shared_all = _chunk(idx=0)
    c_shared_two = _chunk(idx=1)
    c_dense_only = _chunk(idx=2)
    c_lex_only = _chunk(idx=3)
    c_struct_only = _chunk(idx=4)

    ent_id = uuid.uuid4()
    rel_id = uuid.uuid4()

    dense = LaneResult(
        lane="dense",
        status=LaneStatus.AVAILABLE.value,
        candidates=[
            LaneCandidate(chunk=c_dense_only, rank=1, score=0.05),
            LaneCandidate(chunk=c_shared_all, rank=2, score=0.10),
            LaneCandidate(chunk=c_shared_two, rank=3, score=0.15),
        ],
        candidate_count=3,
    )
    lexical = LaneResult(
        lane="lexical",
        status=LaneStatus.AVAILABLE.value,
        candidates=[
            LaneCandidate(chunk=c_shared_all, rank=1, score=2.4),
            LaneCandidate(chunk=c_lex_only, rank=2, score=1.8),
            # Duplicate inside same lane should be ignored cleanly
            LaneCandidate(chunk=c_shared_all, rank=9, score=0.1),
        ],
        candidate_count=2,
    )
    structural = LaneResult(
        lane="structural",
        status=LaneStatus.AVAILABLE.value,
        candidates=[
            LaneCandidate(
                chunk=c_shared_two,
                rank=1,
                score=10.0,
                matched_entity_ids=(ent_id,),
                matched_relationship_ids=(rel_id,),
            ),
            LaneCandidate(
                chunk=c_shared_all,
                rank=2,
                score=8.0,
                matched_entity_ids=(ent_id,),
            ),
            LaneCandidate(
                chunk=c_struct_only,
                rank=3,
                score=4.0,
                matched_entity_ids=(ent_id,),
            ),
        ],
        candidate_count=3,
    )

    fused = ReciprocalRankFusion(k=60).fuse(
        [dense, lexical, structural],
        limit=10,
        candidate_limit_per_lane=10,
    )
    ids = [item.chunk.id for item in fused]
    assert len(ids) == 5
    assert len(set(ids)) == 5

    # c_shared_all appears in all 3 lanes: 1/62 + 1/61 + 1/62
    assert fused[0].chunk.id == c_shared_all.id
    expected_top = (1.0 / 62) + (1.0 / 61) + (1.0 / 62)
    assert abs(fused[0].rrf_score - round(expected_top, 8)) < 1e-7
    assert fused[0].dense_rank == 2
    assert fused[0].dense_distance == 0.10
    assert fused[0].lexical_rank == 1
    assert fused[0].lexical_score == 2.4
    assert fused[0].structural_rank == 2
    assert fused[0].matched_entity_ids == (ent_id,)

    # c_shared_two appears in 2 lanes: ranks 3 and 1 -> 1/63 + 1/61 > single-lane max (1/61)
    assert fused[1].chunk.id == c_shared_two.id
    assert fused[1].structural_rank == 1
    assert fused[1].matched_relationship_ids == (rel_id,)

    # Deterministic tie-breaking: c_dense_only and c_lex_only have single-lane 1/61 vs 1/62
    assert fused[2].chunk.id == c_dense_only.id

    # Truncation limit enforced cleanly
    top_2 = ReciprocalRankFusion(k=60).fuse([dense, lexical, structural], limit=2)
    assert [x.chunk.id for x in top_2] == [c_shared_all.id, c_shared_two.id]

    # Lane candidate truncation enforced cleanly
    top_from_1 = ReciprocalRankFusion(k=60).fuse(
        [dense, lexical, structural],
        limit=10,
        candidate_limit_per_lane=1,
    )
    assert {x.chunk.id for x in top_from_1} == {
        c_dense_only.id,
        c_shared_all.id,
        c_shared_two.id,
    }


def test_lexical_tokenizers_handle_identifiers_paths_errors_and_sql_injection() -> None:
    query = "AuthService.verify_token src/auth/service.py ERR_503 '; DROP TABLE document_chunks; --"
    lexemes = extract_safe_lexemes(query)
    idents = extract_identifier_terms(query)

    assert "authservice" in lexemes
    assert "auth" in lexemes
    assert "verify" in lexemes
    assert "token" in lexemes
    assert "err" in lexemes
    assert "AuthService.verify_token" in idents
    assert "src/auth/service.py" in idents
    assert "ERR_503" in idents
    # Injection tokens do not turn into raw SQL fragments
    assert extract_safe_lexemes("??? !!! ;;;") == []


def test_evidence_builder_preserves_version_commit_and_upload_honesty() -> None:
    org_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    repo_id = uuid.uuid4()
    snap_id = uuid.uuid4()
    repo_doc_id = uuid.uuid4()
    repo_ver_id = uuid.uuid4()
    doc_doc_id = uuid.uuid4()
    doc_ver_id = uuid.uuid4()

    c_repo = _chunk(doc_id=repo_doc_id, ver_id=repo_ver_id, start_line=12, end_line=24)
    c_doc = _chunk(doc_id=doc_doc_id, ver_id=doc_ver_id, start_line=1, end_line=5)

    scope = ResolvedRetrievalScope(
        organization_id=org_id,
        project_id=proj_id,
        repository_id=None,
        snapshot_id=None,
        source_scope="all",
        language=None,
        path_prefix=None,
        eligible_versions={
            repo_ver_id: EligibleVersionContext(
                organization_id=org_id,
                project_id=proj_id,
                document_id=repo_doc_id,
                document_version_id=repo_ver_id,
                source_type="repo_file",
                file_path="src/auth/tokens.py",
                title="tokens.py",
                language="python",
                repository_id=repo_id,
                repository_full_name="acme/service",
                repository_snapshot_id=snap_id,
                snapshot_commit_sha="commit_2",
                snapshot_tree_sha="tree_2",
                document_version_commit_sha="commit_1",
                git_blob_sha="blob_tok_1",
                version_number=1,
            ),
            doc_ver_id: EligibleVersionContext(
                organization_id=org_id,
                project_id=proj_id,
                document_id=doc_doc_id,
                document_version_id=doc_ver_id,
                source_type="uploaded_doc",
                file_path="runbook.pdf",
                title="Runbook",
                language=None,
                page_count=4,
                version_number=2,
            ),
        },
        eligible_version_ids=(repo_ver_id, doc_ver_id),
        selected_snapshots=(),
        usable_analysis_runs=(),
        structural_unavailable_repos=(),
    )

    fused = ReciprocalRankFusion(k=60).fuse(
        [
            LaneResult(
                lane="dense",
                status=LaneStatus.AVAILABLE.value,
                candidates=[
                    LaneCandidate(chunk=c_repo, rank=1, score=0.11),
                    LaneCandidate(chunk=c_doc, rank=2, score=0.22),
                ],
                candidate_count=2,
            )
        ],
        limit=5,
    )
    ev = EvidenceBuilder().build(fused, scope=scope)
    assert len(ev) == 2

    repo_ev, doc_ev = ev[0], ev[1]
    assert repo_ev.commit_sha == "commit_2"
    assert repo_ev.document_version_commit_sha == "commit_1"
    assert repo_ev.git_blob_sha == "blob_tok_1"
    assert repo_ev.start_line == 12 and repo_ev.end_line == 24

    assert doc_ev.repository_id is None
    assert doc_ev.commit_sha is None
    assert doc_ev.metadata_json["total_pages"] == 4
    assert doc_ev.metadata_json["paragraph_index"] == 2
    assert doc_ev.metadata_json["version_number"] == 2


def test_query_embedding_prefix_and_ollama_no_fallback_failure() -> None:
    det = DeterministicTestEmbeddingProvider()
    vec = det.embed_query("verify_token")
    assert len(vec) == 768
    with pytest.raises(EmbeddingValidationError):
        det.embed_query("   ")

    def _unreachable(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    ollama = OllamaEmbeddingProvider(
        base_url="http://127.0.0.1:11434",
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(_unreachable),
        ),
    )
    assert ollama.is_available() is False
    ollama.close()
