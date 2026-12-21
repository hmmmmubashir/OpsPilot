"""Base Tree-sitter contracts, bounded AST traversal, and diagnostic utilities."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Protocol

from tree_sitter import Node

from app.core.config import Settings

_MULTISPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class ParsingLimits:
    """CPU/memory safety limits enforced around every Tree-sitter parse call."""

    max_file_bytes: int = 262_144
    max_ast_depth: int = 256
    max_ast_nodes: int = 150_000
    timeout_seconds: float = 5.0

    @classmethod
    def from_settings(cls, settings: Settings) -> ParsingLimits:
        """Build bounded limits from application settings."""
        return cls(
            max_file_bytes=settings.oske_max_file_bytes,
            max_ast_depth=settings.oske_max_ast_depth,
            max_ast_nodes=settings.oske_max_ast_nodes,
            timeout_seconds=settings.oske_parse_timeout_seconds,
        )


@dataclass(frozen=True, slots=True)
class ParseDiagnostic:
    """Structured diagnostic emitted during Tree-sitter AST parsing or resource guarding."""

    severity: str  # "info" | "warning" | "error"
    code: str
    message: str
    path: str
    start_line: int | None = None
    end_line: int | None = None


@dataclass(frozen=True, slots=True)
class ParsedEntity:
    """Normalized structural entity extracted from a single file's CST."""

    local_id: str
    parent_local_id: str | None
    entity_type: str
    name: str
    qualified_name: str
    start_line: int
    end_line: int
    start_byte: int
    end_byte: int
    signature: str | None = None
    docstring: str | None = None
    content_hash: str | None = None
    metadata_json: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ParsedRelationshipHint:
    """Candidate directed edge captured from AST syntax before cross-file resolution."""

    source_local_id: str
    relationship_type: str
    target_name: str
    target_qualified_hint: str | None = None
    target_kind_hint: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    start_byte: int | None = None
    end_byte: int | None = None
    metadata_json: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ParseFileResult:
    """Complete per-file parse output returned by AST extractors."""

    path: str
    language: str | None
    grammar_name: str | None
    grammar_version: str | None
    parsed_ok: bool
    has_syntax_errors: bool
    skipped_reason: str | None = None
    package_or_module: str | None = None
    entities: tuple[ParsedEntity, ...] = ()
    relationship_hints: tuple[ParsedRelationshipHint, ...] = ()
    diagnostics: tuple[ParseDiagnostic, ...] = ()


class ASTExtractor(Protocol):
    """Language-specific AST extraction contract."""

    language_key: str
    grammar_package: str

    def extract(
        self,
        *,
        path: str,
        source_bytes: bytes,
        root_node: Node,
        limits: ParsingLimits,
        deadline: float,
    ) -> tuple[str | None, list[ParsedEntity], list[ParsedRelationshipHint], list[ParseDiagnostic]]:
        """Extract normalized module/package name, entities, relationship hints, & diagnostics."""
        ...


def node_text(source_bytes: bytes, node: Node | None) -> str:
    """Decode UTF-8 slice for a Tree-sitter node safely without mutating offsets."""
    if node is None:
        return ""
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def normalize_inline_signature(text: str, *, max_len: int = 512) -> str:
    """Collapse internal whitespace cleanly for deterministic signature formatting."""
    compact = _MULTISPACE_RE.sub(" ", text).strip()
    if len(compact) <= max_len:
        return compact
    return f"{compact[: max_len - 3].rstrip()}..."


def sha256_text(text: str) -> str:
    """Return hex SHA-256 digest of a UTF-8 string."""
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def line_span(node: Node) -> tuple[int, int, int, int]:
    """Return `(start_line, end_line, start_byte, end_byte)` with 1-based line numbers."""
    start_line = node.start_point.row + 1
    end_line = max(start_line, node.end_point.row + 1)
    return start_line, end_line, node.start_byte, node.end_byte


def module_name_from_path(file_path: str) -> str:
    """Derive clean dotted module name from repository-relative POSIX file path."""
    posix = PurePosixPath(file_path)
    parts = list(posix.parts)
    if parts:
        stem = posix.stem
        if posix.suffix.lower() in {".py", ".pyi"} and stem == "__init__":
            parts = parts[:-1]
        else:
            parts[-1] = stem
    clean = [p for p in parts if p not in {"", "."}]
    return ".".join(clean) if clean else file_path


def detect_oske_language(file_path: str, declared_language: str | None = None) -> str | None:
    """Resolve granular OSKE parser key (`python`, `java`, `javascript`, `typescript`, `tsx`)."""
    suffix = PurePosixPath(file_path).suffix.lower()
    if suffix == ".tsx":
        return "tsx"
    if suffix in {".ts", ".mts", ".cts"}:
        return "typescript"
    if suffix in {".js", ".jsx", ".mjs", ".cjs"}:
        return "javascript"
    if suffix in {".py", ".pyi"}:
        return "python"
    if suffix == ".java":
        return "java"
    lang = (declared_language or "").lower()
    if lang in {"python", "java", "javascript", "typescript", "tsx"}:
        return lang
    return None


def collect_syntax_diagnostics(
    root_node: Node,
    *,
    path: str,
    max_nodes: int,
    max_diagnostics: int = 25,
) -> tuple[bool, list[ParseDiagnostic]]:
    """Inspect bounded CST nodes for Tree-sitter ERROR / MISSING syntax problems."""
    if not root_node.has_error:
        return False, []

    diagnostics: list[ParseDiagnostic] = []
    stack: list[Node] = [root_node]
    visited = 0
    while stack and visited < max_nodes and len(diagnostics) < max_diagnostics:
        current = stack.pop()
        visited += 1
        if current.is_error or current.is_missing:
            s_line, e_line, _, _ = line_span(current)
            code = "syntax_missing_token" if current.is_missing else "syntax_error"
            msg = (
                f"Missing expected syntax near '{current.type}'."
                if current.is_missing
                else "Tree-sitter reported a syntax error."
            )
            diagnostics.append(
                ParseDiagnostic(
                    severity="warning",
                    code=code,
                    message=msg,
                    path=path,
                    start_line=s_line,
                    end_line=e_line,
                )
            )
            if current.is_error:
                continue
        for child in reversed(current.children):
            if child.has_error or child.is_missing:
                stack.append(child)
    return True, diagnostics
