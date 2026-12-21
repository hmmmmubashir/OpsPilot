"""Line-aware deterministic source code chunker (no Tree-sitter in Milestone 2)."""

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

_PYTHON_SYMBOL_RE = re.compile(r"^(?:async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
_JAVA_KT_SYMBOL_RE = re.compile(
    r"^(?:public|protected|private|internal|abstract|final|static|sealed|open|data|\s)*"
    r"(?:class|interface|enum|record|object|fun)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
_JS_TS_SYMBOL_RE = re.compile(
    r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?"
    r"(?:function|class|interface|type|enum)\s+([A-Za-z_$][A-Za-z0-9_$]*)"
)
_JS_TS_CONST_FN_RE = re.compile(
    r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?\("
)
_GO_RUST_SYMBOL_RE = re.compile(
    r"^(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?"
    r"(?:func\s+(?:\([^)]+\)\s*)?|fn\s+|struct\s+|impl(?:\s*<[^>]+>)?\s+|trait\s+|enum\s+)"
    r"([A-Za-z_][A-Za-z0-9_]*)"
)

_IMPORT_LINE_RE = re.compile(
    r"^\s*(?:"
    r"import\s+|from\s+\S+\s+import\s+|package\s+|use\s+|using\s+|"
    r"require\(|#include\b|export\s+\*\s+from\s+"
    r")"
)
_COMMENT_OR_DIRECTIVE_RE = re.compile(r"^\s*(?:#|//|/\*|\*|\*/|\"\"\"|''')")

_PYTHON_LANGS = {"python"}
_JVM_LANGS = {"java", "kotlin", "groovy"}
_JS_TS_LANGS = {"javascript", "typescript"}
_GO_RUST_LANGS = {"go", "rust"}


def _detect_top_level_symbol(line_text: str, language: str | None) -> str | None:
    """Detect deterministic top-level declaration names via regex (no AST)."""
    lang = (language or "").lower()
    stripped = line_text.strip()
    if not stripped:
        return None
    if lang in _PYTHON_LANGS:
        # Only match column-0 definitions/classes so nested methods stay within class context.
        if line_text[:1] in {" ", "\t"}:
            return None
        match = _PYTHON_SYMBOL_RE.match(stripped)
        return match.group(1) if match else None
    if lang in _JVM_LANGS:
        if len(line_text) - len(line_text.lstrip(" ")) > 4:
            return None
        match = _JAVA_KT_SYMBOL_RE.match(stripped)
        return match.group(1) if match else None
    if lang in _JS_TS_LANGS:
        if line_text[:1] in {" ", "\t"}:
            return None
        match = _JS_TS_SYMBOL_RE.match(stripped) or _JS_TS_CONST_FN_RE.match(stripped)
        return match.group(1) if match else None
    if lang in _GO_RUST_LANGS:
        if line_text[:1] in {" ", "\t"}:
            return None
        match = _GO_RUST_SYMBOL_RE.match(stripped)
        return match.group(1) if match else None
    return None


class SourceCodeChunker:
    """Deterministic line-aware source chunker preserving imports, symbols, and exact lines."""

    def supports(self, chunk_input: ChunkInput) -> bool:
        lang = (chunk_input.language or "").lower()
        lower_path = chunk_input.file_path.lower()
        if lang in {"markdown", "rst", "text", "plaintext"}:
            return False
        if lower_path.endswith((".md", ".markdown", ".mdx", ".rst", ".txt", ".pdf", ".docx")):
            return False
        return chunk_input.source_type == "repo_file" or bool(lang)

    def chunk(self, chunk_input: ChunkInput, config: ChunkingConfig) -> list[ChunkDraft]:
        numbered = split_numbered_lines(chunk_input.content_text)
        if not numbered:
            return []

        lang = (chunk_input.language or "").lower()
        units: list[LineUnit] = []
        cursor = 0
        total = len(numbered)

        # 1. Extract leading import/package block when clearly present.
        import_buf: list[tuple[int, str]] = []
        saw_import = False
        while cursor < total:
            line_no, line_text = numbered[cursor]
            stripped = line_text.strip()
            if _IMPORT_LINE_RE.match(line_text):
                saw_import = True
                import_buf.append((line_no, line_text))
                cursor += 1
                continue
            if not stripped or _COMMENT_OR_DIRECTIVE_RE.match(line_text):
                if _detect_top_level_symbol(line_text, lang):
                    break
                import_buf.append((line_no, line_text))
                cursor += 1
                continue
            break

        if saw_import and import_buf:
            while import_buf and not import_buf[0][1].strip():
                import_buf.pop(0)
            while import_buf and not import_buf[-1][1].strip():
                import_buf.pop()
            if import_buf:
                units.append(
                    LineUnit(
                        start_line=import_buf[0][0],
                        end_line=import_buf[-1][0],
                        lines=tuple(text for _, text in import_buf),
                        chunk_kind=DocumentChunkKind.CODE_IMPORTS.value,
                        section_path="imports",
                        metadata={"prevent_merge": True},
                    )
                )
        else:
            cursor = 0

        # 2. Group remaining code lines into symbol-aware or blank-line-separated blocks.
        current_buf: list[tuple[int, str]] = []
        current_symbol: str | None = None
        current_kind = DocumentChunkKind.CODE_BLOCK.value

        def _flush_code_buf() -> None:
            nonlocal current_buf
            while current_buf and not current_buf[0][1].strip():
                current_buf.pop(0)
            while current_buf and not current_buf[-1][1].strip():
                current_buf.pop()
            if current_buf:
                units.append(
                    LineUnit(
                        start_line=current_buf[0][0],
                        end_line=current_buf[-1][0],
                        lines=tuple(text for _, text in current_buf),
                        chunk_kind=current_kind,
                        section_path=current_symbol,
                    )
                )
            current_buf = []

        while cursor < total:
            line_no, line_text = numbered[cursor]
            detected = _detect_top_level_symbol(line_text, lang)
            if detected:
                # Include immediately preceding decorator/comment lines attached to this symbol.
                attached_prefix: list[tuple[int, str]] = []
                while current_buf and (
                    current_buf[-1][1].lstrip().startswith(("@", "#", "//"))
                ):
                    attached_prefix.insert(0, current_buf.pop())
                _flush_code_buf()
                current_symbol = detected
                current_kind = DocumentChunkKind.CODE_SYMBOL.value
                current_buf = attached_prefix + [(line_no, line_text)]
                cursor += 1
                continue

            if not line_text.strip():
                # Keep blank lines inside an active top-level symbol unless no symbol was detected.
                if current_symbol is None:
                    _flush_code_buf()
                elif current_buf:
                    current_buf.append((line_no, line_text))
                cursor += 1
                continue

            current_buf.append((line_no, line_text))
            cursor += 1

        _flush_code_buf()
        return pack_units_to_chunks(
            units,
            chunk_input=chunk_input,
            config=config,
            default_chunk_kind=DocumentChunkKind.CODE_BLOCK.value,
        )
