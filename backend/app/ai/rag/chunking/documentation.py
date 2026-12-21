"""Deterministic chunkers for Markdown, reStructuredText, plaintext, PDF, and DOCX."""

from __future__ import annotations

import re

from app.ai.rag.chunking.base import (
    ChunkDraft,
    ChunkingConfig,
    ChunkInput,
    LineUnit,
    pack_units_to_chunks,
    split_numbered_lines,
)
from app.models.document_chunk import DocumentChunkKind

_ATX_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_SETEXT_UNDERLINE_RE = re.compile(r"^\s{0,3}(=+|-+)\s*$")
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_RST_ADORNMENT_RE = re.compile(r"^([=\-~^\"#*+_`:.<>])\1{2,}\s*$")
_RST_DIRECTIVE_RE = re.compile(r"^\s*\.\.\s+[a-zA-Z0-9_-]+::")

_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_PDF_MIME = "application/pdf"


def _is_markdown(chunk_input: ChunkInput) -> bool:
    if (chunk_input.language or "").lower() == "markdown":
        return True
    lower_path = chunk_input.file_path.lower()
    return lower_path.endswith((".md", ".markdown", ".mdx"))


def _is_rst(chunk_input: ChunkInput) -> bool:
    if (chunk_input.language or "").lower() == "rst":
        return True
    return chunk_input.file_path.lower().endswith(".rst")


class MarkdownChunker:
    """Heading- and fence-aware deterministic Markdown chunker."""

    def supports(self, chunk_input: ChunkInput) -> bool:
        return _is_markdown(chunk_input)

    def chunk(self, chunk_input: ChunkInput, config: ChunkingConfig) -> list[ChunkDraft]:
        numbered = split_numbered_lines(chunk_input.content_text)
        if not numbered:
            return []

        units: list[LineUnit] = []
        heading_stack: list[tuple[int, str]] = []
        buf: list[tuple[int, str]] = []
        fence_char: str | None = None
        fence_len = 0

        def _current_section() -> str | None:
            return " > ".join(title for _, title in heading_stack) or None

        def _flush_buf(*, force_kind: str = DocumentChunkKind.DOC_SECTION.value) -> None:
            nonlocal buf
            while buf and not buf[0][1].strip():
                buf.pop(0)
            while buf and not buf[-1][1].strip():
                buf.pop()
            if buf:
                units.append(
                    LineUnit(
                        start_line=buf[0][0],
                        end_line=buf[-1][0],
                        lines=tuple(text for _, text in buf),
                        chunk_kind=force_kind,
                        section_path=_current_section(),
                    )
                )
            buf = []

        idx = 0
        total = len(numbered)
        while idx < total:
            line_no, line_text = numbered[idx]
            fence_match = _FENCE_RE.match(line_text)
            if fence_match:
                marker = fence_match.group(1)
                if fence_char is None:
                    fence_char = marker[0]
                    fence_len = len(marker)
                    buf.append((line_no, line_text))
                    idx += 1
                    continue
                if marker[0] == fence_char and len(marker) >= fence_len:
                    buf.append((line_no, line_text))
                    fence_char = None
                    fence_len = 0
                    idx += 1
                    continue

            if fence_char is not None:
                buf.append((line_no, line_text))
                idx += 1
                continue

            atx_match = _ATX_HEADING_RE.match(line_text)
            if atx_match and atx_match.group(2).strip():
                _flush_buf()
                level = len(atx_match.group(1))
                title = atx_match.group(2).strip()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, title))
                buf.append((line_no, line_text))
                idx += 1
                continue

            if (
                idx + 1 < total
                and line_text.strip()
                and not line_text.lstrip().startswith(("#", "-", "*", ">", "`"))
            ):
                next_no, next_text = numbered[idx + 1]
                setext_match = _SETEXT_UNDERLINE_RE.match(next_text)
                if setext_match and len(next_text.strip()) >= 2:
                    _flush_buf()
                    level = 1 if setext_match.group(1).startswith("=") else 2
                    title = line_text.strip()
                    while heading_stack and heading_stack[-1][0] >= level:
                        heading_stack.pop()
                    heading_stack.append((level, title))
                    buf.append((line_no, line_text))
                    buf.append((next_no, next_text))
                    idx += 2
                    continue

            if not line_text.strip():
                _flush_buf()
                idx += 1
                continue

            buf.append((line_no, line_text))
            idx += 1

        _flush_buf()
        return pack_units_to_chunks(
            units,
            chunk_input=chunk_input,
            config=config,
            default_chunk_kind=DocumentChunkKind.DOC_SECTION.value,
        )


class RestructuredTextChunker:
    """Section-underline-aware reStructuredText chunker."""

    def supports(self, chunk_input: ChunkInput) -> bool:
        return _is_rst(chunk_input)

    def chunk(self, chunk_input: ChunkInput, config: ChunkingConfig) -> list[ChunkDraft]:
        numbered = split_numbered_lines(chunk_input.content_text)
        if not numbered:
            return []

        units: list[LineUnit] = []
        adornment_order: list[str] = []
        heading_stack: list[tuple[int, str]] = []
        buf: list[tuple[int, str]] = []

        def _level_for_char(ch: str) -> int:
            if ch not in adornment_order:
                adornment_order.append(ch)
            return adornment_order.index(ch) + 1

        def _current_section() -> str | None:
            return " > ".join(title for _, title in heading_stack) or None

        def _flush_buf() -> None:
            nonlocal buf
            while buf and not buf[0][1].strip():
                buf.pop(0)
            while buf and not buf[-1][1].strip():
                buf.pop()
            if buf:
                units.append(
                    LineUnit(
                        start_line=buf[0][0],
                        end_line=buf[-1][0],
                        lines=tuple(text for _, text in buf),
                        chunk_kind=DocumentChunkKind.DOC_SECTION.value,
                        section_path=_current_section(),
                    )
                )
            buf = []

        idx = 0
        total = len(numbered)
        while idx < total:
            line_no, line_text = numbered[idx]
            # Underline heading: `Title` followed by `=====`
            if idx + 1 < total and line_text.strip() and not _RST_DIRECTIVE_RE.match(line_text):
                next_no, next_text = numbered[idx + 1]
                underline_match = _RST_ADORNMENT_RE.match(next_text)
                if underline_match and len(next_text.strip()) >= len(line_text.strip()):
                    _flush_buf()
                    level = _level_for_char(underline_match.group(1))
                    title = line_text.strip()
                    while heading_stack and heading_stack[-1][0] >= level:
                        heading_stack.pop()
                    heading_stack.append((level, title))
                    buf.append((line_no, line_text))
                    buf.append((next_no, next_text))
                    idx += 2
                    continue

            if not line_text.strip():
                _flush_buf()
                idx += 1
                continue

            buf.append((line_no, line_text))
            idx += 1

        _flush_buf()
        return pack_units_to_chunks(
            units,
            chunk_input=chunk_input,
            config=config,
            default_chunk_kind=DocumentChunkKind.DOC_SECTION.value,
        )


class StructuredDocumentChunker:
    """Paragraph- and block-aware chunker for plaintext, PDF, and DOCX documents."""

    def supports(self, chunk_input: ChunkInput) -> bool:
        lang = (chunk_input.language or "").lower()
        mime = (chunk_input.mime_type or "").lower()
        lower_path = chunk_input.file_path.lower()
        return (
            chunk_input.source_type == "uploaded_doc"
            or mime in {_PDF_MIME, _DOCX_MIME, "text/plain"}
            or lang in {"text", "plaintext"}
            or lower_path.endswith((".txt", ".pdf", ".docx"))
        )

    def chunk(self, chunk_input: ChunkInput, config: ChunkingConfig) -> list[ChunkDraft]:
        numbered = split_numbered_lines(chunk_input.content_text)
        if not numbered:
            return []

        mime = (chunk_input.mime_type or "").lower()
        lower_path = chunk_input.file_path.lower()
        is_pdf = mime == _PDF_MIME or lower_path.endswith(".pdf")
        is_docx = mime == _DOCX_MIME or lower_path.endswith(".docx")

        units: list[LineUnit] = []
        buf: list[tuple[int, str]] = []
        block_index = 0

        def _flush_block() -> None:
            nonlocal buf, block_index
            while buf and not buf[0][1].strip():
                buf.pop(0)
            while buf and not buf[-1][1].strip():
                buf.pop()
            if not buf:
                buf = []
                return

            meta: dict[str, object] = {"block_index": block_index}
            if is_docx:
                meta["document_format"] = "docx"
                # `_extract_docx_text` formats tables as `"col1 | col2"`.
                if all(" | " in text for _, text in buf):
                    meta["docx_block_kind"] = "table_rows"
                else:
                    meta["docx_block_kind"] = "paragraph"
            elif is_pdf:
                meta["document_format"] = "pdf"
                meta["page_granularity"] = "document_level"

            units.append(
                LineUnit(
                    start_line=buf[0][0],
                    end_line=buf[-1][0],
                    lines=tuple(text for _, text in buf),
                    chunk_kind=DocumentChunkKind.TEXT_WINDOW.value,
                    section_path=None,
                    metadata=meta,
                )
            )
            block_index += 1
            buf = []

        for line_no, line_text in numbered:
            if not line_text.strip():
                _flush_block()
            else:
                buf.append((line_no, line_text))
        _flush_block()

        return pack_units_to_chunks(
            units,
            chunk_input=chunk_input,
            config=config,
            default_chunk_kind=DocumentChunkKind.TEXT_WINDOW.value,
        )
