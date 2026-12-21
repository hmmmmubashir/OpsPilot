"""Tree-sitter parser registry, pinned grammar fingerprint, and safe CPU entry point."""

from __future__ import annotations

import hashlib
import importlib.metadata
import time
from dataclasses import dataclass

import tree_sitter_java as ts_java
import tree_sitter_javascript as ts_javascript
import tree_sitter_python as ts_python
import tree_sitter_typescript as ts_typescript
from tree_sitter import Language, Parser

from app.ai.oske.parsing.base import (
    ASTExtractor,
    ParseDiagnostic,
    ParseFileResult,
    ParsingLimits,
    collect_syntax_diagnostics,
    detect_oske_language,
)
from app.ai.oske.parsing.java_extractor import JavaASTExtractor
from app.ai.oske.parsing.js_ts_extractor import JavaScriptTypeScriptASTExtractor
from app.ai.oske.parsing.python_extractor import PythonASTExtractor


def _pkg_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:  # pragma: no cover
        return "unknown"


@dataclass(frozen=True, slots=True)
class RegisteredLanguage:
    """Bundled Tree-sitter Language object paired with its AST extractor."""

    language_key: str
    grammar_package: str
    grammar_version: str
    ts_language: Language
    extractor: ASTExtractor


class TreeSitterParserRegistry:
    """Predictable, zero-network registry of pinned Tree-sitter grammars & AST extractors."""

    def __init__(self, languages: dict[str, RegisteredLanguage]) -> None:
        self._languages = dict(languages)
        ts_ver = _pkg_version("tree-sitter")
        parts = [f"tree-sitter=={ts_ver}"] + [
            f"{key}:{spec.grammar_package}=={spec.grammar_version}"
            for key, spec in sorted(self._languages.items())
        ]
        self._fingerprint_raw = "|".join(parts)
        self._grammar_fingerprint = hashlib.sha256(
            self._fingerprint_raw.encode("utf-8")
        ).hexdigest()[:24]

    @property
    def grammar_fingerprint(self) -> str:
        """Deterministic short fingerprint of tree-sitter and all registered grammars."""
        return self._grammar_fingerprint

    @property
    def supported_languages(self) -> tuple[str, ...]:
        """Return canonical language keys registered in this parser registry."""
        return tuple(sorted(self._languages))

    def supports(self, file_path: str, declared_language: str | None = None) -> bool:
        """Return True when file extension or language resolves to a registered grammar."""
        key = detect_oske_language(file_path, declared_language)
        return key in self._languages if key is not None else False

    def parse_source(
        self,
        *,
        path: str,
        content_text: str,
        declared_language: str | None = None,
        limits: ParsingLimits | None = None,
    ) -> ParseFileResult:
        """Parse UTF-8 source text using Tree-sitter without ever executing source code."""
        effective_limits = limits or ParsingLimits()
        lang_key = detect_oske_language(path, declared_language)
        if lang_key is None or lang_key not in self._languages:
            return ParseFileResult(
                path=path,
                language=declared_language,
                grammar_name=None,
                grammar_version=None,
                parsed_ok=False,
                has_syntax_errors=False,
                skipped_reason="unsupported_language",
                diagnostics=(
                    ParseDiagnostic(
                        severity="info",
                        code="unsupported_language",
                        message=f"No Tree-sitter grammar registered for '{path}'.",
                        path=path,
                    ),
                ),
            )

        if not content_text or not content_text.strip():
            spec = self._languages[lang_key]
            return ParseFileResult(
                path=path,
                language=lang_key,
                grammar_name=spec.grammar_package,
                grammar_version=spec.grammar_version,
                parsed_ok=True,
                has_syntax_errors=False,
                skipped_reason="empty_file",
                diagnostics=(
                    ParseDiagnostic(
                        severity="info",
                        code="empty_file",
                        message="Skipped empty file cleanly.",
                        path=path,
                    ),
                ),
            )

        if "\x00" in content_text:
            return ParseFileResult(
                path=path,
                language=lang_key,
                grammar_name=None,
                grammar_version=None,
                parsed_ok=False,
                has_syntax_errors=False,
                skipped_reason="binary_nul_detected",
                diagnostics=(
                    ParseDiagnostic(
                        severity="warning",
                        code="binary_nul_detected",
                        message="Skipped file containing NUL byte.",
                        path=path,
                    ),
                ),
            )

        source_bytes = content_text.encode("utf-8", errors="replace")
        if len(source_bytes) > effective_limits.max_file_bytes:
            spec = self._languages[lang_key]
            return ParseFileResult(
                path=path,
                language=lang_key,
                grammar_name=spec.grammar_package,
                grammar_version=spec.grammar_version,
                parsed_ok=False,
                has_syntax_errors=False,
                skipped_reason="file_too_large",
                diagnostics=(
                    ParseDiagnostic(
                        severity="warning",
                        code="file_too_large",
                        message=(
                            f"File byte size ({len(source_bytes)}) exceeds max_file_bytes "
                            f"({effective_limits.max_file_bytes})."
                        ),
                        path=path,
                    ),
                ),
            )

        spec = self._languages[lang_key]
        timeout_micros = max(1, int(effective_limits.timeout_seconds * 1_000_000))
        parser = Parser(spec.ts_language, timeout_micros=timeout_micros)
        deadline = time.monotonic() + effective_limits.timeout_seconds

        def _timeout_result() -> ParseFileResult:
            parser.reset()
            return ParseFileResult(
                path=path,
                language=lang_key,
                grammar_name=spec.grammar_package,
                grammar_version=spec.grammar_version,
                parsed_ok=False,
                has_syntax_errors=False,
                skipped_reason="parse_timeout",
                diagnostics=(
                    ParseDiagnostic(
                        severity="warning",
                        code="parse_timeout",
                        message=(
                            "Tree-sitter parsing exceeded timeout "
                            f"({effective_limits.timeout_seconds:.3f}s)."
                        ),
                        path=path,
                    ),
                ),
            )

        try:
            tree = parser.parse(source_bytes)
        except ValueError as exc:
            if "parsing failed" in str(exc).lower():
                return _timeout_result()
            parser.reset()
            raise

        if tree is None:
            return _timeout_result()

        root_node = tree.root_node

        has_syntax_errors, syntax_diags = collect_syntax_diagnostics(
            root_node,
            path=path,
            max_nodes=effective_limits.max_ast_nodes,
        )
        pkg_or_mod, entities, hints, extract_diags = spec.extractor.extract(
            path=path,
            source_bytes=source_bytes,
            root_node=root_node,
            limits=effective_limits,
            deadline=deadline,
        )

        return ParseFileResult(
            path=path,
            language=lang_key,
            grammar_name=spec.grammar_package,
            grammar_version=spec.grammar_version,
            parsed_ok=True,
            has_syntax_errors=has_syntax_errors,
            skipped_reason=None,
            package_or_module=pkg_or_mod,
            entities=tuple(entities),
            relationship_hints=tuple(hints),
            diagnostics=tuple(syntax_diags + extract_diags),
        )


def build_default_parser_registry() -> TreeSitterParserRegistry:
    """Create the default Tree-sitter parser registry for Python, Java, JS, TS, and TSX."""
    py_ver = _pkg_version("tree-sitter-python")
    java_ver = _pkg_version("tree-sitter-java")
    js_ver = _pkg_version("tree-sitter-javascript")
    ts_ver = _pkg_version("tree-sitter-typescript")

    return TreeSitterParserRegistry(
        languages={
            "python": RegisteredLanguage(
                language_key="python",
                grammar_package="tree-sitter-python",
                grammar_version=py_ver,
                ts_language=Language(ts_python.language()),
                extractor=PythonASTExtractor(),
            ),
            "java": RegisteredLanguage(
                language_key="java",
                grammar_package="tree-sitter-java",
                grammar_version=java_ver,
                ts_language=Language(ts_java.language()),
                extractor=JavaASTExtractor(),
            ),
            "javascript": RegisteredLanguage(
                language_key="javascript",
                grammar_package="tree-sitter-javascript",
                grammar_version=js_ver,
                ts_language=Language(ts_javascript.language()),
                extractor=JavaScriptTypeScriptASTExtractor(
                    language_key="javascript",
                    grammar_package="tree-sitter-javascript",
                ),
            ),
            "typescript": RegisteredLanguage(
                language_key="typescript",
                grammar_package="tree-sitter-typescript",
                grammar_version=ts_ver,
                ts_language=Language(ts_typescript.language_typescript()),
                extractor=JavaScriptTypeScriptASTExtractor(
                    language_key="typescript",
                    grammar_package="tree-sitter-typescript",
                ),
            ),
            "tsx": RegisteredLanguage(
                language_key="tsx",
                grammar_package="tree-sitter-typescript",
                grammar_version=ts_ver,
                ts_language=Language(ts_typescript.language_tsx()),
                extractor=JavaScriptTypeScriptASTExtractor(
                    language_key="tsx",
                    grammar_package="tree-sitter-typescript",
                ),
            ),
        }
    )
