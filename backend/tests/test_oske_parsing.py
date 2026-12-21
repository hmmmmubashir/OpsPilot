"""Unit tests for Tree-sitter parsing across Python, Java, JS, TS, TSX, and resource limits."""

from __future__ import annotations

from unittest.mock import patch

import tree_sitter

from app.ai.oske.parsing import ParsingLimits, build_default_parser_registry
from app.ai.oske.parsing import registry as parsing_registry_module
from app.models.oske import CodeEntityType, CodeRelationshipType


def test_python_ast_extractor_nested_decorators_docstrings_and_calls() -> None:
    src = "\n".join(
        [
            '"""Module docstring."""',
            "from app.auth import verify_token",
            "import logging",
            "",
            "@dataclass",
            "class AuthService(BaseService):",
            '    """Handles session checks."""',
            "    def __init__(self, secret: str) -> None:",
            "        self.secret = secret",
            "",
            "    @staticmethod",
            "    def validate(token: str) -> bool:",
            "        def inner_check(val: str) -> bool:",
            "            return bool(val)",
            "        verify_token(token)",
            "        return inner_check(token)",
        ]
    )
    registry = build_default_parser_registry()
    res = registry.parse_source(path="app/services/auth.py", content_text=src)

    assert res.parsed_ok is True
    assert res.has_syntax_errors is False
    assert res.language == "python"
    assert res.package_or_module == "app.services.auth"

    by_type = {e.entity_type: [] for e in res.entities}
    for ent in res.entities:
        by_type.setdefault(ent.entity_type, []).append(ent)

    cls = by_type[CodeEntityType.CLASS.value][0]
    assert cls.name == "AuthService"
    assert cls.qualified_name == "app.services.auth.AuthService"
    assert cls.docstring == "Handles session checks."
    assert cls.metadata_json["decorators"] == ["@dataclass"]
    assert cls.metadata_json["bases"] == ["BaseService"]
    assert cls.start_line == 6 and cls.end_line == 16

    ctor = by_type[CodeEntityType.CONSTRUCTOR.value][0]
    assert ctor.name == "__init__"
    assert ctor.parent_local_id == cls.local_id

    method = by_type[CodeEntityType.METHOD.value][0]
    assert method.name == "validate"
    assert method.metadata_json["decorators"] == ["@staticmethod"]

    nested_fn = by_type[CodeEntityType.FUNCTION.value][0]
    assert nested_fn.name == "inner_check"
    assert nested_fn.parent_local_id == method.local_id
    assert nested_fn.qualified_name == "app.services.auth.AuthService.validate.inner_check"

    assert len(by_type[CodeEntityType.IMPORT.value]) == 2
    call_targets = [
        h.target_name
        for h in res.relationship_hints
        if h.relationship_type == CodeRelationshipType.CALLS.value
    ]
    assert "verify_token" in call_targets
    assert "inner_check" in call_targets


def test_java_ast_extractor_overloads_records_interfaces_and_inheritance() -> None:
    java_src = "\n".join(
        [
            "package com.acme.auth;",
            "import java.util.UUID;",
            "",
            "public interface TokenValidator {",
            "    boolean check(String raw);",
            "}",
            "",
            "public class JwtValidator extends BaseValidator implements TokenValidator {",
            "    public JwtValidator(String issuer) {}",
            "    public boolean check(String raw) { return true; }",
            "    public boolean check(UUID id, int flags) { return this.check(id.toString()); }",
            "}",
            "",
            "public record SessionInfo(UUID userId, String role) {}",
        ]
    )
    registry = build_default_parser_registry()
    res = registry.parse_source(
        path="src/main/java/com/acme/auth/JwtValidator.java", content_text=java_src
    )

    assert res.parsed_ok is True
    assert res.has_syntax_errors is False
    assert res.language == "java"
    assert res.package_or_module == "com.acme.auth"

    methods = [e for e in res.entities if e.entity_type == CodeEntityType.METHOD.value]
    check_methods = [m for m in methods if m.name == "check" and "JwtValidator" in m.qualified_name]
    assert len(check_methods) == 2
    assert (
        check_methods[0].metadata_json["overload_signature"]
        != check_methods[1].metadata_json["overload_signature"]
    )
    assert check_methods[0].signature != check_methods[1].signature

    assert any(
        e.entity_type == CodeEntityType.INTERFACE.value and e.name == "TokenValidator"
        for e in res.entities
    )
    assert any(
        e.entity_type == CodeEntityType.CONSTRUCTOR.value and e.name == "JwtValidator"
        for e in res.entities
    )
    assert any(
        e.entity_type == CodeEntityType.RECORD.value and e.name == "SessionInfo"
        for e in res.entities
    )

    assert any(
        h.relationship_type == CodeRelationshipType.EXTENDS.value
        and h.target_name == "BaseValidator"
        for h in res.relationship_hints
    )
    assert any(
        h.relationship_type == CodeRelationshipType.IMPLEMENTS.value
        and h.target_name == "TokenValidator"
        for h in res.relationship_hints
    )


def test_js_ts_and_tsx_extractors_cover_classes_interfaces_aliases_enums_and_arrows() -> None:
    tsx_src = "\n".join(
        [
            "import React from 'react';",
            "import { apiClient } from './apiClient';",
            "",
            "export interface AuthProps { userId: string; }",
            "export type SessionState = AuthProps | null;",
            "export enum Role { Owner = 'owner', Viewer = 'viewer' }",
            "",
            "export class ClientService extends BaseClient implements AuthProps {",
            "  userId: string = '';",
            "  fetch(): SessionState { return apiClient.get(); }",
            "}",
            "",
            "export const UserBadge = ({ userId }: AuthProps) => {",
            "  const inner = () => userId;",
            "  return <span>{inner()}</span>;",
            "};",
        ]
    )
    js_src = "\n".join(
        [
            "import { helper } from './helper';",
            "class Runner { run() { return helper(); } }",
            "const runArrow = () => new Runner().run();",
        ]
    )

    registry = build_default_parser_registry()
    res_tsx = registry.parse_source(path="src/components/UserBadge.tsx", content_text=tsx_src)
    assert res_tsx.parsed_ok is True
    assert res_tsx.has_syntax_errors is False
    assert res_tsx.language == "tsx"
    assert any(
        e.entity_type == CodeEntityType.INTERFACE.value and e.name == "AuthProps"
        for e in res_tsx.entities
    )
    assert any(
        e.entity_type == CodeEntityType.TYPE_ALIAS.value and e.name == "SessionState"
        for e in res_tsx.entities
    )
    assert any(
        e.entity_type == CodeEntityType.ENUM.value and e.name == "Role" for e in res_tsx.entities
    )
    assert any(
        e.entity_type == CodeEntityType.ARROW_FUNCTION.value and e.name == "UserBadge"
        for e in res_tsx.entities
    )
    assert any(
        e.entity_type == CodeEntityType.ARROW_FUNCTION.value and e.name == "inner"
        for e in res_tsx.entities
    )

    res_js = registry.parse_source(path="src/runner.js", content_text=js_src)
    assert res_js.parsed_ok is True
    assert res_js.language == "javascript"
    assert any(
        e.entity_type == CodeEntityType.CLASS.value and e.name == "Runner" for e in res_js.entities
    )
    assert any(
        e.entity_type == CodeEntityType.ARROW_FUNCTION.value and e.name == "runArrow"
        for e in res_js.entities
    )


def test_syntax_errors_unsupported_empty_binary_and_resource_limits() -> None:
    registry = build_default_parser_registry()

    malformed_py = "def ok():\n    return 1\n\ndef broken(:\n    pass\n"
    res_bad = registry.parse_source(path="bad.py", content_text=malformed_py)
    assert res_bad.parsed_ok is True
    assert res_bad.has_syntax_errors is True
    assert any(d.code in {"syntax_error", "syntax_missing_token"} for d in res_bad.diagnostics)
    assert any(e.name == "ok" for e in res_bad.entities)

    res_unsupported = registry.parse_source(path="docs/README.md", content_text="# Title")
    assert res_unsupported.parsed_ok is False
    assert res_unsupported.skipped_reason == "unsupported_language"

    res_empty = registry.parse_source(path="empty.py", content_text="   \n")
    assert res_empty.parsed_ok is True
    assert res_empty.skipped_reason == "empty_file"

    res_nul = registry.parse_source(path="bin.py", content_text="def f():\x00 pass")
    assert res_nul.parsed_ok is False
    assert res_nul.skipped_reason == "binary_nul_detected"

    res_large = registry.parse_source(
        path="big.py",
        content_text="x = 1\n" * 500,
        limits=ParsingLimits(max_file_bytes=64),
    )
    assert res_large.parsed_ok is False
    assert res_large.skipped_reason == "file_too_large"

    deep_nested = (
        "def f():\n"
        + "".join("    " * (i + 1) + "if True:\n" for i in range(15))
        + "    " * 16
        + "pass\n"
    )
    res_depth = registry.parse_source(
        path="deep.py",
        content_text=deep_nested,
        limits=ParsingLimits(max_ast_depth=6),
    )
    assert res_depth.parsed_ok is True
    assert any(d.code == "ast_depth_exceeded" for d in res_depth.diagnostics)


def test_tree_sitter_parser_timeout_enforced_and_recovers_for_subsequent_files() -> None:
    """Verify real tree-sitter timeout_micros enforcement, reset, and AST deadline checks."""
    registry = build_default_parser_registry()
    recorded_timeouts: list[int] = []
    real_parser_cls = tree_sitter.Parser

    def _spied_parser(language: tree_sitter.Language, *, timeout_micros: int = 0):
        recorded_timeouts.append(timeout_micros)
        return real_parser_cls(language, timeout_micros=timeout_micros)

    # 1. Configured timeout_seconds is passed as timeout_micros to tree_sitter.Parser
    with patch.object(parsing_registry_module, "Parser", side_effect=_spied_parser):
        ok_res = registry.parse_source(
            path="ok.py",
            content_text="def ok() -> int:\n    return 1\n",
            limits=ParsingLimits(timeout_seconds=1.25),
        )
    assert ok_res.parsed_ok is True
    assert recorded_timeouts == [1_250_000]

    # 2. Real Tree-sitter C parser timeout (no mocking parser.parse) -> parse_timeout
    heavy_expr = "def f():\n    return (" + ("1 + " * 5000) + "0)\n"
    res_timeout = registry.parse_source(
        path="slow.py",
        content_text=heavy_expr,
        limits=ParsingLimits(timeout_seconds=0.000001),
    )
    assert res_timeout.parsed_ok is False
    assert res_timeout.has_syntax_errors is False
    assert res_timeout.skipped_reason == "parse_timeout"
    assert [d.code for d in res_timeout.diagnostics] == ["parse_timeout"]

    # 3. Also verify tree is None timeout path resets parser cleanly without touching root_node
    class _NoneTimeoutParser:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.reset_called = False

        def parse(self, _source: bytes) -> None:
            return None

        def reset(self) -> None:
            self.reset_called = True

    fake_parser = _NoneTimeoutParser()
    with patch.object(parsing_registry_module, "Parser", return_value=fake_parser):
        res_none = registry.parse_source(
            path="none_timeout.py",
            content_text="def x(): pass\n",
            limits=ParsingLimits(timeout_seconds=0.5),
        )
    assert fake_parser.reset_called is True
    assert res_none.parsed_ok is False
    assert res_none.skipped_reason == "parse_timeout"

    # 4. Subsequent files parse cleanly with normal timeout limits after prior timeout
    res_next = registry.parse_source(
        path="after_timeout.py",
        content_text="def healthy(x: int) -> int:\n    return x + 1\n",
    )
    assert res_next.parsed_ok is True
    assert any(e.name == "healthy" for e in res_next.entities)

    # 5. AST traversal deadline continues emitting parse_timeout_budget_exceeded
    ticks = iter([100.0, 105.0, 106.0, 107.0])
    with patch("time.monotonic", side_effect=lambda: next(ticks, 108.0)):
        res_extract_budget = registry.parse_source(
            path="budget.py",
            content_text="def a():\n    return 1\n",
            limits=ParsingLimits(timeout_seconds=2.0),
        )
    assert res_extract_budget.parsed_ok is True
    assert any(d.code == "parse_timeout_budget_exceeded" for d in res_extract_budget.diagnostics)
