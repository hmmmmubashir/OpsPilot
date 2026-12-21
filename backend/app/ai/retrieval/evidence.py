"""Canonical evidence builder pairing fused chunks with version-pinned provenance."""

from __future__ import annotations

import uuid

from app.ai.retrieval.models import (
    FusedChunkCandidate,
    ResolvedRetrievalScope,
    RetrievedEvidence,
)


class EvidenceBuilder:
    """Assembles traceable RetrievedEvidence payloads without modifying raw source text."""

    def build(
        self,
        fused_candidates: list[FusedChunkCandidate],
        *,
        scope: ResolvedRetrievalScope,
    ) -> list[RetrievedEvidence]:
        """Convert fused chunk candidates into citation-complete RetrievedEvidence records."""
        results: list[RetrievedEvidence] = []
        for fused in fused_candidates:
            chunk = fused.chunk
            ver_ctx = scope.eligible_versions.get(chunk.document_version_id)
            if ver_ctx is None:
                continue

            meta = dict(chunk.metadata_json)
            meta.setdefault("version_number", ver_ctx.version_number)
            if ver_ctx.page_count is not None:
                meta.setdefault("total_pages", ver_ctx.page_count)

            ev_namespace = ver_ctx.repository_snapshot_id or ver_ctx.document_version_id
            evidence_id = uuid.uuid5(chunk.id, str(ev_namespace))

            results.append(
                RetrievedEvidence(
                    evidence_id=evidence_id,
                    chunk_id=chunk.id,
                    organization_id=ver_ctx.organization_id,
                    project_id=ver_ctx.project_id,
                    document_id=ver_ctx.document_id,
                    document_version_id=ver_ctx.document_version_id,
                    repository_id=ver_ctx.repository_id,
                    repository_full_name=ver_ctx.repository_full_name,
                    repository_snapshot_id=ver_ctx.repository_snapshot_id,
                    commit_sha=ver_ctx.snapshot_commit_sha,
                    tree_sha=ver_ctx.snapshot_tree_sha,
                    document_version_commit_sha=ver_ctx.document_version_commit_sha,
                    git_blob_sha=ver_ctx.git_blob_sha,
                    source_type=ver_ctx.source_type,
                    file_path=ver_ctx.file_path,
                    language=chunk.language or ver_ctx.language,
                    chunk_kind=chunk.chunk_kind,
                    section_path=chunk.section_path,
                    start_line=chunk.start_line,
                    end_line=chunk.end_line,
                    content=chunk.content,
                    metadata_json=meta,
                    rrf_score=fused.rrf_score,
                    dense_rank=fused.dense_rank,
                    dense_distance=fused.dense_distance,
                    lexical_rank=fused.lexical_rank,
                    lexical_score=fused.lexical_score,
                    structural_rank=fused.structural_rank,
                    matched_entity_ids=fused.matched_entity_ids,
                    matched_relationship_ids=fused.matched_relationship_ids,
                    embedding_model=chunk.embedding_model,
                    embedding_model_revision=chunk.embedding_model_revision,
                    chunker_version=chunk.chunker_version,
                )
            )
        return results
