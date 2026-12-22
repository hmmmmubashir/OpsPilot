"""Investigation evidence catalogue and deterministic citation validator."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from app.ai.agents.contracts import (
    EvidenceCatalogItem,
    EvidenceCitationRef,
    InvestigationScope,
    SupportClassification,
    ValidatedCitation,
)
from app.ai.retrieval.models import RetrievedEvidence


def _lanes_for_evidence(ev: RetrievedEvidence) -> list[str]:
    lanes: list[str] = []
    if ev.dense_rank is not None:
        lanes.append("dense")
    if ev.lexical_rank is not None:
        lanes.append("lexical")
    if ev.structural_rank is not None:
        lanes.append("structural")
    return lanes


class EvidenceCatalog:
    """Version-pinned, deduplicated evidence registry scoped to a single investigation run."""

    def __init__(
        self,
        *,
        scope: InvestigationScope,
        max_items: int = 16,
        max_excerpt_chars: int = 2000,
    ) -> None:
        self._scope = scope
        self._max_items = max_items
        self._max_excerpt_chars = max_excerpt_chars
        self._items_by_ref: dict[str, EvidenceCatalogItem] = {}
        self._ref_by_chunk_id: dict[uuid.UUID, str] = {}
        self._pinned_repo_snapshots: dict[uuid.UUID, uuid.UUID | None] = {}
        self.warnings: list[str] = []

    @property
    def items(self) -> list[EvidenceCatalogItem]:
        return list(self._items_by_ref.values())

    @property
    def pinned_repo_snapshots(self) -> dict[uuid.UUID, uuid.UUID | None]:
        return dict(self._pinned_repo_snapshots)

    def get(self, evidence_ref: str) -> EvidenceCatalogItem | None:
        return self._items_by_ref.get(evidence_ref)

    def add_retrieved(
        self, evidence_list: Sequence[RetrievedEvidence]
    ) -> list[EvidenceCatalogItem]:
        """Validate scope and snapshot consistency, then register items with stable E# refs."""
        added: list[EvidenceCatalogItem] = []
        for ev in evidence_list:
            if (
                ev.organization_id != self._scope.organization_id
                or ev.project_id != self._scope.project_id
            ):
                self.warnings.append(
                    f"Rejected cross-tenant evidence chunk_id={ev.chunk_id} "
                    f"(org={ev.organization_id}, proj={ev.project_id})."
                )
                continue

            if (
                self._scope.repository_id is not None
                and ev.source_type == "repo_file"
                and ev.repository_id != self._scope.repository_id
            ):
                self.warnings.append(
                    f"Rejected out-of-scope repository evidence path={ev.file_path}."
                )
                continue

            if self._scope.snapshot_id is not None and ev.source_type == "repo_file":
                if ev.repository_snapshot_id != self._scope.snapshot_id:
                    self.warnings.append(
                        f"Rejected mixed-snapshot evidence path={ev.file_path} "
                        f"(snapshot={ev.repository_snapshot_id} != {self._scope.snapshot_id})."
                    )
                    continue

            if ev.source_type == "repo_file" and ev.repository_id is not None:
                existing_snap = self._pinned_repo_snapshots.get(ev.repository_id)
                if ev.repository_id in self._pinned_repo_snapshots:
                    if existing_snap != ev.repository_snapshot_id:
                        self.warnings.append(
                            f"Prevented mixing snapshot {ev.repository_snapshot_id} with pinned "
                            f"snapshot {existing_snap} for repo {ev.repository_id}."
                        )
                        continue
                else:
                    self._pinned_repo_snapshots[ev.repository_id] = ev.repository_snapshot_id

            if ev.chunk_id in self._ref_by_chunk_id:
                continue

            if len(self._items_by_ref) >= self._max_items:
                break

            ref = f"E{len(self._items_by_ref) + 1}"
            excerpt = ev.content
            if len(excerpt) > self._max_excerpt_chars:
                excerpt = f"{excerpt[: self._max_excerpt_chars - 15].rstrip()}\n...[truncated]"

            item = EvidenceCatalogItem(
                evidence_ref=ref,
                evidence_id=ev.evidence_id,
                chunk_id=ev.chunk_id,
                organization_id=ev.organization_id,
                project_id=ev.project_id,
                document_id=ev.document_id,
                document_version_id=ev.document_version_id,
                repository_id=ev.repository_id,
                repository_full_name=ev.repository_full_name,
                repository_snapshot_id=ev.repository_snapshot_id,
                commit_sha=ev.commit_sha,
                tree_sha=ev.tree_sha,
                document_version_commit_sha=ev.document_version_commit_sha,
                git_blob_sha=ev.git_blob_sha,
                source_type=ev.source_type,
                file_path=ev.file_path,
                language=ev.language,
                chunk_kind=ev.chunk_kind,
                section_path=ev.section_path,
                start_line=ev.start_line,
                end_line=ev.end_line,
                excerpt=excerpt,
                rrf_score=ev.rrf_score,
                retrieval_lanes=_lanes_for_evidence(ev),
                matched_entity_ids=list(ev.matched_entity_ids),
                matched_relationship_ids=list(ev.matched_relationship_ids),
            )
            self._items_by_ref[ref] = item
            self._ref_by_chunk_id[ev.chunk_id] = ref
            added.append(item)

        return added

    def to_prompt_dicts(self) -> list[dict[str, object]]:
        """Project sanitized bounded catalog metadata for LLM agent consumption."""
        return [
            {
                "evidence_ref": item.evidence_ref,
                "file_path": item.file_path,
                "source_type": item.source_type,
                "start_line": item.start_line,
                "end_line": item.end_line,
                "commit_sha": item.commit_sha or item.document_version_commit_sha or "",
                "excerpt": item.excerpt,
            }
            for item in self._items_by_ref.values()
        ]


class DeterministicCitationValidator:
    """Deterministic proof-of-existence validator separating citation checks from LLM semantics."""

    def validate_citations(
        self,
        citation_refs: Sequence[EvidenceCitationRef],
        *,
        catalog: EvidenceCatalog,
        scope: InvestigationScope,
    ) -> tuple[list[ValidatedCitation], list[str]]:
        """Verify every cited evidence_ref exists, matches scope, and resolves cleanly."""
        validated: list[ValidatedCitation] = []
        diagnostics: list[str] = []
        seen_refs: set[str] = set()

        for cite in citation_refs:
            ref = cite.evidence_ref.strip()
            entry = catalog.get(ref)
            if entry is None:
                diagnostics.append(f"Rejected fabricated or unknown evidence_ref '{ref}'.")
                continue

            if (
                entry.organization_id != scope.organization_id
                or entry.project_id != scope.project_id
            ):
                diagnostics.append(
                    f"Rejected cross-tenant evidence_ref '{ref}' ({entry.file_path})."
                )
                continue

            if (
                scope.repository_id is not None
                and entry.source_type == "repo_file"
                and entry.repository_id != scope.repository_id
            ):
                diagnostics.append(
                    f"Rejected out-of-scope repository citation '{ref}' ({entry.file_path})."
                )
                continue

            if (
                scope.snapshot_id is not None
                and entry.source_type == "repo_file"
                and entry.repository_snapshot_id != scope.snapshot_id
            ):
                diagnostics.append(
                    f"Rejected snapshot-mismatched citation '{ref}' "
                    f"({entry.repository_snapshot_id} != {scope.snapshot_id})."
                )
                continue

            if cite.claimed_file_path is not None and cite.claimed_file_path != entry.file_path:
                diagnostics.append(
                    f"Rejected mismatched file_path claim '{cite.claimed_file_path}' for "
                    f"'{ref}' (authoritative '{entry.file_path}')."
                )
                continue

            if cite.claimed_start_line is not None and (
                cite.claimed_start_line < entry.start_line
                or cite.claimed_start_line > entry.end_line
            ):
                diagnostics.append(
                    f"Rejected out-of-range claimed_start_line={cite.claimed_start_line} "
                    f"for '{ref}' ({entry.start_line}-{entry.end_line})."
                )
                continue

            if cite.claimed_end_line is not None and (
                cite.claimed_end_line < entry.start_line or cite.claimed_end_line > entry.end_line
            ):
                diagnostics.append(
                    f"Rejected out-of-range claimed_end_line={cite.claimed_end_line} "
                    f"for '{ref}' ({entry.start_line}-{entry.end_line})."
                )
                continue

            if ref in seen_refs:
                continue
            seen_refs.add(ref)

            validated.append(
                ValidatedCitation(
                    evidence_ref=entry.evidence_ref,
                    evidence_item_id=entry.evidence_id,
                    chunk_id=entry.chunk_id,
                    document_id=entry.document_id,
                    document_version_id=entry.document_version_id,
                    repository_id=entry.repository_id,
                    repository_snapshot_id=entry.repository_snapshot_id,
                    file_path=entry.file_path,
                    source_type=entry.source_type,
                    language=entry.language,
                    start_line=entry.start_line,
                    end_line=entry.end_line,
                    commit_sha=entry.commit_sha or entry.document_version_commit_sha,
                    git_blob_sha=entry.git_blob_sha,
                    relevance_note=cite.relevance_note,
                )
            )

        return validated, diagnostics

    def enforce_support_classification(
        self,
        *,
        title: str,
        claimed_status: SupportClassification,
        validated_citations: Sequence[ValidatedCitation],
    ) -> tuple[SupportClassification, list[str]]:
        """Prevent unsupported claims without valid citations from being marked supported."""
        if (
            claimed_status
            in {
                SupportClassification.SUPPORTED,
                SupportClassification.PARTIALLY_SUPPORTED,
            }
            and not validated_citations
        ):
            return SupportClassification.UNSUPPORTED, [
                f"Downgraded finding '{title}' from '{claimed_status.value}' to "
                f"'unsupported' because zero citations survived deterministic validation."
            ]
        return claimed_status, []
