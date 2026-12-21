"""Base contracts, line attribution helpers, and chunker registry for Task 08 RAG indexing."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.ai.rag.embeddings import (
    NOMIC_SPECIAL_TOKEN_OVERHEAD,
    EmbeddingTask,
    estimate_token_count,
)
from app.core.config import Settings

_MAX_CONTEXT_PREFIX_CHARS = 512
_SPECIAL_TOKEN_BUFFER = NOMIC_SPECIAL_TOKEN_OVERHEAD + 6


@dataclass(frozen=True, slots=True)
class ChunkingConfig:
    """Deterministic chunker bounds tuned to Nomic's 8,192-token input limit."""

    target_tokens: int = 500
    overlap_tokens: int = 75
    max_tokens: int = 1000
    min_tokens: int = 40
    max_input_chars: int = 24_000
    max_input_tokens: int = 8192
    chunker_version: str = "v1"

    def __post_init__(self) -> None:
        if self.min_tokens < 1:
            raise ValueError("min_tokens must be >= 1")
        if self.target_tokens < self.min_tokens:
            raise ValueError("target_tokens must be >= min_tokens")
        if self.max_tokens < self.target_tokens:
            raise ValueError("max_tokens must be >= target_tokens")
        if self.overlap_tokens < 0 or self.overlap_tokens >= self.target_tokens:
            raise ValueError("overlap_tokens must be in [0, target_tokens)")
        if self.max_tokens + 256 > self.max_input_tokens:
            raise ValueError("max_tokens leaves insufficient prefix headroom for max_input_tokens")

    @classmethod
    def from_settings(cls, settings: Settings) -> ChunkingConfig:
        """Construct ChunkingConfig from validated application settings."""
        return cls(
            target_tokens=settings.ai_chunk_target_tokens,
            overlap_tokens=settings.ai_chunk_overlap_tokens,
            max_tokens=settings.ai_chunk_max_tokens,
            min_tokens=settings.ai_chunk_min_tokens,
            max_input_chars=settings.ai_embedding_max_input_chars,
            max_input_tokens=settings.ai_embedding_max_input_tokens,
            chunker_version=settings.ai_chunker_version,
        )


@dataclass(frozen=True, slots=True)
class ChunkInput:
    """Normalized document or source-file input passed to chunking strategies."""

    content_text: str
    source_type: str
    file_path: str
    title: str
    language: str | None = None
    mime_type: str | None = None
    page_count: int | None = None
    commit_sha: str | None = None
    git_blob_sha: str | None = None
    document_version_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    """Deterministic pre-embedding chunk ready for canonical hashing and vector generation."""

    chunk_index: int
    chunk_kind: str
    section_path: str | None
    language: str | None
    start_line: int
    end_line: int
    token_count: int
    content: str
    context_prefix: str | None
    metadata_json: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LineUnit:
    """Contiguous logical unit of normalized source lines prior to token packing."""

    start_line: int
    end_line: int
    lines: tuple[str, ...]
    chunk_kind: str
    section_path: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


class DocumentChunker(Protocol):
    """Strategy interface implemented by format-specific deterministic chunkers."""

    def supports(self, chunk_input: ChunkInput) -> bool:
        """Return True when this strategy handles the given input format/language."""
        ...

    def chunk(self, chunk_input: ChunkInput, config: ChunkingConfig) -> list[ChunkDraft]:
        """Split chunk_input deterministically into ordered ChunkDraft items."""
        ...


def split_numbered_lines(text: str) -> list[tuple[int, str]]:
    """Split normalized LF text into 1-based `(line_number, line_text)` pairs."""
    if not text:
        return []
    raw_lines = text.split("\n")
    # Preserve exact line numbering, ignoring a single trailing newline artifact.
    if raw_lines and raw_lines[-1] == "":
        raw_lines = raw_lines[:-1]
    return [(idx, line) for idx, line in enumerate(raw_lines, start=1)]


def build_context_prefix(
    chunk_input: ChunkInput,
    *,
    section_path: str | None = None,
    chunk_kind: str | None = None,
) -> str | None:
    """Build compact descriptive context metadata kept strictly separate from chunk.content."""
    parts: list[str] = [f"path: {chunk_input.file_path}"]
    if chunk_input.language:
        parts.append(f"lang: {chunk_input.language}")
    elif chunk_input.source_type == "uploaded_doc" and chunk_input.title:
        parts.append(f"doc: {chunk_input.title}")
    if section_path:
        parts.append(f"section: {section_path}")
    if chunk_kind:
        parts.append(f"kind: {chunk_kind}")
    if chunk_input.commit_sha:
        parts.append(f"commit: {chunk_input.commit_sha[:12]}")

    prefix = " | ".join(parts).strip()
    if not prefix:
        return None
    if len(prefix) > _MAX_CONTEXT_PREFIX_CHARS:
        prefix = prefix[:_MAX_CONTEXT_PREFIX_CHARS].rstrip()
    return prefix


def effective_content_budgets(
    config: ChunkingConfig,
    context_prefix: str | None,
) -> tuple[int, int]:
    """Compute safe `(max_tokens, max_chars)` budgets for raw content after prefix overhead."""
    base_prefix = f"{EmbeddingTask.DOCUMENT.value}: "
    prefix_overhead_str = f"{base_prefix}{context_prefix}\n\n" if context_prefix else base_prefix
    prefix_tokens = estimate_token_count(prefix_overhead_str) + _SPECIAL_TOKEN_BUFFER
    token_budget = min(config.max_tokens, max(16, config.max_input_tokens - prefix_tokens))
    char_budget = max(128, config.max_input_chars - len(prefix_overhead_str))
    return token_budget, char_budget


def split_long_line_segments(
    line_text: str,
    *,
    max_tokens: int,
    max_chars: int,
) -> list[str]:
    """Split an oversized single line cleanly while preserving every non-whitespace character."""
    stripped = line_text.strip()
    if not stripped:
        return []
    if estimate_token_count(line_text) <= max_tokens and len(line_text) <= max_chars:
        return [line_text]

    segments: list[str] = []
    # Conservative char target aligned with token density (~3 chars/token fallback safety).
    target_chars = max(64, min(max_chars, max_tokens * 3))
    start = 0
    total_len = len(line_text)

    while start < total_len:
        end = min(total_len, start + target_chars)
        if end < total_len:
            split_at = -1
            for sep in (" ", ",", ";", ")", "]", "}", ".", "/", "\\"):
                idx = line_text.rfind(sep, start + max(16, target_chars // 2), end)
                if idx > split_at:
                    split_at = idx + 1
            if split_at > start:
                end = split_at

        piece = line_text[start:end].strip()
        while piece and (
            estimate_token_count(piece) > max_tokens or len(piece) > max_chars
        ):
            # Shrink deterministically when dense identifiers pack >1 token per 3 chars.
            end = start + max(16, (end - start) * 2 // 3)
            piece = line_text[start:end].strip()

        if piece:
            segments.append(piece)
        start = end if end > start else start + 1

    return segments


def _take_line_overlap(
    entries: list[tuple[int, str]],
    *,
    overlap_tokens: int,
) -> list[tuple[int, str]]:
    """Take trailing complete lines up to `overlap_tokens` for continuity between chunks."""
    if overlap_tokens <= 0 or len(entries) <= 1:
        return []
    selected: list[tuple[int, str]] = []
    running_text = ""
    # Never carry the entire chunk forward; leave at least the first line behind.
    for line_no, line_text in reversed(entries[1:]):
        candidate = f"{line_text}\n{running_text}" if running_text else line_text
        if selected and estimate_token_count(candidate) > overlap_tokens:
            break
        selected.append((line_no, line_text))
        running_text = candidate
        if estimate_token_count(running_text) >= overlap_tokens:
            break
    selected.reverse()
    return selected


def pack_units_to_chunks(
    units: list[LineUnit],
    *,
    chunk_input: ChunkInput,
    config: ChunkingConfig,
    default_chunk_kind: str,
) -> list[ChunkDraft]:
    """Pack logical line units deterministically into size-bounded, line-accurate ChunkDrafts."""
    if not units:
        return []

    raw_chunks: list[tuple[list[tuple[int, str]], str, str | None, dict[str, Any]]] = []

    def _emit_entries(
        entries: list[tuple[int, str]],
        chunk_kind: str,
        section_path: str | None,
        metadata: dict[str, Any],
    ) -> None:
        cleaned = list(entries)
        while cleaned and not cleaned[0][1].strip():
            cleaned.pop(0)
        while cleaned and not cleaned[-1][1].strip():
            cleaned.pop()
        if not cleaned:
            return
        text = "\n".join(line for _, line in cleaned)
        if not text.strip():
            return
        raw_chunks.append((cleaned, chunk_kind, section_path, dict(metadata)))

    for unit in units:
        unit_prefix = build_context_prefix(
            chunk_input,
            section_path=unit.section_path,
            chunk_kind=unit.chunk_kind,
        )
        max_tok, max_chr = effective_content_budgets(config, unit_prefix)
        unit_entries = [
            (unit.start_line + offset, line) for offset, line in enumerate(unit.lines)
        ]

        # Try merging adjacent same-section small units unless already large.
        unit_text = "\n".join(line for _, line in unit_entries)
        if (
            raw_chunks
            and raw_chunks[-1][1] == unit.chunk_kind
            and raw_chunks[-1][2] == unit.section_path
            and not unit.metadata.get("prevent_merge")
            and not raw_chunks[-1][3].get("split_segment")
        ):
            prev_entries, prev_kind, prev_sec, prev_meta = raw_chunks[-1]
            prev_tok = estimate_token_count("\n".join(line for _, line in prev_entries))
            combined_entries = prev_entries + unit_entries
            combined_text = "\n".join(line for _, line in combined_entries)
            if (
                prev_tok < config.target_tokens
                and estimate_token_count(combined_text) <= config.target_tokens
                and len(combined_text) <= max_chr
                and estimate_token_count(combined_text) <= max_tok
            ):
                merged_meta = dict(prev_meta)
                merged_meta.update(unit.metadata)
                raw_chunks[-1] = (combined_entries, prev_kind, prev_sec, merged_meta)
                continue

        if (
            unit_text.strip()
            and estimate_token_count(unit_text) <= max_tok
            and len(unit_text) <= max_chr
        ):
            _emit_entries(unit_entries, unit.chunk_kind, unit.section_path, unit.metadata)
            continue

        # Split oversized unit along line boundaries with configurable overlap.
        current: list[tuple[int, str]] = []
        for line_no, line_text in unit_entries:
            line_tok = estimate_token_count(line_text)
            if line_tok > max_tok or len(line_text) > max_chr:
                if current:
                    _emit_entries(current, unit.chunk_kind, unit.section_path, unit.metadata)
                    current = []
                segments = split_long_line_segments(
                    line_text,
                    max_tokens=max_tok,
                    max_chars=max_chr,
                )
                for seg_idx, segment in enumerate(segments):
                    seg_meta = dict(unit.metadata)
                    seg_meta["split_segment"] = True
                    seg_meta["line_segment_index"] = seg_idx
                    seg_meta["line_segment_total"] = len(segments)
                    _emit_entries(
                        [(line_no, segment)],
                        unit.chunk_kind,
                        unit.section_path,
                        seg_meta,
                    )
                continue

            candidate = current + [(line_no, line_text)]
            candidate_text = "\n".join(line for _, line in candidate)
            if current and (
                estimate_token_count(candidate_text) > min(config.target_tokens, max_tok)
                or len(candidate_text) > max_chr
            ):
                _emit_entries(current, unit.chunk_kind, unit.section_path, unit.metadata)
                overlap = _take_line_overlap(current, overlap_tokens=config.overlap_tokens)
                # Ensure overlap + new line does not immediately exceed max bounds.
                overlap_candidate = "\n".join(line for _, line in overlap + [(line_no, line_text)])
                if (
                    estimate_token_count(overlap_candidate) > max_tok
                    or len(overlap_candidate) > max_chr
                ):
                    overlap = []
                current = overlap + [(line_no, line_text)]
            else:
                current = candidate

        if current:
            _emit_entries(current, unit.chunk_kind, unit.section_path, unit.metadata)

    # Merge tiny trailing fragments in the same section when safe under max bounds.
    compacted: list[tuple[list[tuple[int, str]], str, str | None, dict[str, Any]]] = []
    for entries, kind, sec_path, meta in raw_chunks:
        text = "\n".join(line for _, line in entries)
        tok = estimate_token_count(text)
        if (
            compacted
            and tok < config.min_tokens
            and compacted[-1][1] == kind
            and compacted[-1][2] == sec_path
            and not meta.get("split_segment")
            and not compacted[-1][3].get("split_segment")
        ):
            prev_entries, prev_kind, prev_sec, prev_meta = compacted[-1]
            # Avoid duplicating overlapped lines if merging tail right after an overlapped chunk.
            last_prev_line = prev_entries[-1][0]
            tail_dedup = [e for e in entries if e[0] > last_prev_line] or entries
            merged = prev_entries + tail_dedup
            merged_text = "\n".join(line for _, line in merged)
            prefix = build_context_prefix(chunk_input, section_path=prev_sec, chunk_kind=prev_kind)
            max_tok, max_chr = effective_content_budgets(config, prefix)
            if estimate_token_count(merged_text) <= max_tok and len(merged_text) <= max_chr:
                merged_meta = dict(prev_meta)
                merged_meta.update(meta)
                compacted[-1] = (merged, prev_kind, prev_sec, merged_meta)
                continue
        compacted.append((entries, kind, sec_path, meta))

    drafts: list[ChunkDraft] = []
    for idx, (entries, kind, sec_path, meta) in enumerate(compacted):
        content = "\n".join(line for _, line in entries)
        start_line = entries[0][0]
        end_line = entries[-1][0]
        context_prefix = build_context_prefix(
            chunk_input,
            section_path=sec_path,
            chunk_kind=kind or default_chunk_kind,
        )
        enriched_meta: dict[str, Any] = {
            "source_type": chunk_input.source_type,
            "file_path": chunk_input.file_path,
            **meta,
        }
        if chunk_input.commit_sha:
            enriched_meta["commit_sha"] = chunk_input.commit_sha
        if chunk_input.git_blob_sha:
            enriched_meta["git_blob_sha"] = chunk_input.git_blob_sha
        if chunk_input.page_count is not None:
            enriched_meta["total_pages"] = chunk_input.page_count

        drafts.append(
            ChunkDraft(
                chunk_index=idx,
                chunk_kind=kind or default_chunk_kind,
                section_path=sec_path,
                language=chunk_input.language,
                start_line=start_line,
                end_line=end_line,
                token_count=estimate_token_count(content),
                content=content,
                context_prefix=context_prefix,
                metadata_json=enriched_meta,
            )
        )
    return drafts


class ChunkerRegistry:
    """Ordered dispatcher picking the first specialized chunker supporting an input."""

    def __init__(self, strategies: list[DocumentChunker]) -> None:
        self._strategies = list(strategies)

    def chunk_document(
        self,
        chunk_input: ChunkInput,
        config: ChunkingConfig,
    ) -> list[ChunkDraft]:
        """Chunk normalized document content or return empty list when blank."""
        if not chunk_input.content_text or not chunk_input.content_text.strip():
            return []
        for strategy in self._strategies:
            if strategy.supports(chunk_input):
                return strategy.chunk(chunk_input, config)
        raise ValueError(
            f"No chunking strategy matched source_type={chunk_input.source_type!r} "
            f"language={chunk_input.language!r} file_path={chunk_input.file_path!r}."
        )
