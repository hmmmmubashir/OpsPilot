"""Tree-sitter Python AST extractor for modules, classes, defs, decorators, and calls."""

from __future__ import annotations

import time
from typing import Any

from tree_sitter import Node

from app.ai.oske.parsing.base import (
    ParsedEntity,
    ParseDiagnostic,
    ParsedRelationshipHint,
    ParsingLimits,
    line_span,
    module_name_from_path,
    node_text,
    normalize_inline_signature,
    sha256_text,
)
from app.models.oske import CodeEntityType, CodeRelationshipType


def _extract_python_docstring(source_bytes: bytes, body_node: Node | None) -> str | None:
    """Extract leading Python string docstring from a module/class/function block."""
    if body_node is None:
        return None
    for child in body_node.named_children:
        if child.type == "comment":
            continue
        if child.type == "expression_statement" and child.named_child_count == 1:
            expr = child.named_children[0]
            if expr.type == "string":
                raw = node_text(source_bytes, expr).strip()
                for quote in ('"""', "'''", '"', "'"):
                    if raw.startswith(quote) and raw.endswith(quote) and len(raw) >= 2 * len(quote):
                        return raw[len(quote) : -len(quote)].strip() or None
                return raw or None
        break
    return None


def _extract_python_signature(source_bytes: bytes, fn_node: Node, body_node: Node | None) -> str:
    if body_node is not None and body_node.start_byte > fn_node.start_byte:
        header = source_bytes[fn_node.start_byte : body_node.start_byte].decode(
            "utf-8", errors="replace"
        )
        return normalize_inline_signature(header.rstrip().rstrip(":"))
    return normalize_inline_signature(node_text(source_bytes, fn_node).split("\n")[0])


def _clean_dotted_target(raw: str) -> str:
    return raw.strip().replace(" ", "")


class PythonASTExtractor:
    """Extracts Python modules, classes, nested functions/classes, imports, and calls."""

    language_key = "python"
    grammar_package = "tree-sitter-python"

    def extract(
        self,
        *,
        path: str,
        source_bytes: bytes,
        root_node: Node,
        limits: ParsingLimits,
        deadline: float,
    ) -> tuple[str | None, list[ParsedEntity], list[ParsedRelationshipHint], list[ParseDiagnostic]]:
        entities: list[ParsedEntity] = []
        hints: list[ParsedRelationshipHint] = []
        diagnostics: list[ParseDiagnostic] = []
        visited_nodes = 0

        module_qname = module_name_from_path(path)
        s_line, e_line, s_byte, e_byte = line_span(root_node)
        module_local_id = f"mod:{module_qname}"
        entities.append(
            ParsedEntity(
                local_id=module_local_id,
                parent_local_id=None,
                entity_type=CodeEntityType.MODULE.value,
                name=module_qname.split(".")[-1],
                qualified_name=module_qname,
                start_line=s_line,
                end_line=e_line,
                start_byte=s_byte,
                end_byte=e_byte,
                signature=f"module {module_qname}",
                docstring=_extract_python_docstring(source_bytes, root_node),
                content_hash=sha256_text(node_text(source_bytes, root_node)),
                metadata_json={"path": path},
            )
        )

        # Iterative explicit stack tracks scope & AST depth cleanly against pathological nesting.
        # Entry: (node, depth, scope_local_id, scope_qname, inside_class, decorators)
        stack: list[tuple[Node, int, str, str, bool, tuple[str, ...]]] = [
            (child, 1, module_local_id, module_qname, False, ())
            for child in reversed(root_node.children)
        ]

        while stack:
            if time.monotonic() > deadline:
                diagnostics.append(
                    ParseDiagnostic(
                        severity="warning",
                        code="parse_timeout_budget_exceeded",
                        message="Python AST traversal stopped after timeout budget.",
                        path=path,
                    )
                )
                break
            visited_nodes += 1
            if visited_nodes > limits.max_ast_nodes:
                diagnostics.append(
                    ParseDiagnostic(
                        severity="warning",
                        code="ast_node_budget_exceeded",
                        message=f"AST traversal reached max_ast_nodes ({limits.max_ast_nodes}).",
                        path=path,
                    )
                )
                break

            node, depth, scope_id, scope_qname, inside_class, pending_decorators = stack.pop()
            if depth > limits.max_ast_depth:
                diagnostics.append(
                    ParseDiagnostic(
                        severity="warning",
                        code="ast_depth_exceeded",
                        message=(
                            f"Skipped subtree exceeding max_ast_depth ({limits.max_ast_depth})."
                        ),
                        path=path,
                        start_line=node.start_point.row + 1,
                        end_line=node.end_point.row + 1,
                    )
                )
                continue

            ntype = node.type
            if ntype == "decorated_definition":
                decs: list[str] = []
                definition: Node | None = None
                for child in node.children:
                    if child.type == "decorator":
                        decs.append(normalize_inline_signature(node_text(source_bytes, child)))
                    elif child.type in {"class_definition", "function_definition"}:
                        definition = child
                if definition is not None:
                    stack.append(
                        (definition, depth + 1, scope_id, scope_qname, inside_class, tuple(decs))
                    )
                continue

            if ntype in {"import_statement", "import_from_statement"}:
                imp_text = normalize_inline_signature(node_text(source_bytes, node))
                sl, el, sb, eb = line_span(node)
                imp_id = f"imp:{sb}:{eb}"
                meta: dict[str, Any] = {"raw": imp_text}

                imported_targets: list[str] = []
                if ntype == "import_statement":
                    for child in node.named_children:
                        target_name = ""
                        if child.type == "aliased_import":
                            name_node = child.child_by_field_name("name")
                            target_name = node_text(source_bytes, name_node)
                        elif child.type == "dotted_name":
                            target_name = node_text(source_bytes, child)
                        if target_name:
                            imported_targets.append(_clean_dotted_target(target_name))
                else:
                    mod_node = node.child_by_field_name("module_name")
                    mod_raw = _clean_dotted_target(node_text(source_bytes, mod_node))
                    imported_names: list[str] = []
                    for child in node.named_children:
                        if child == mod_node:
                            continue
                        if child.type == "aliased_import":
                            n = child.child_by_field_name("name")
                            if n:
                                imported_names.append(node_text(source_bytes, n).strip())
                        elif child.type in {"dotted_name", "wildcard_import"}:
                            imported_names.append(node_text(source_bytes, child).strip())
                    meta["module_name"] = mod_raw
                    meta["imported_names"] = imported_names
                    if mod_raw:
                        imported_targets.append(mod_raw)
                        for sym in imported_names:
                            if sym and sym != "*":
                                imported_targets.append(f"{mod_raw}.{sym}")

                entities.append(
                    ParsedEntity(
                        local_id=imp_id,
                        parent_local_id=scope_id,
                        entity_type=CodeEntityType.IMPORT.value,
                        name=imp_text[:200],
                        qualified_name=f"{scope_qname}.import:{sl}",
                        start_line=sl,
                        end_line=el,
                        start_byte=sb,
                        end_byte=eb,
                        signature=imp_text,
                        content_hash=sha256_text(imp_text),
                        metadata_json=meta,
                    )
                )
                for tgt in dict.fromkeys(imported_targets):
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=scope_id,
                            relationship_type=CodeRelationshipType.IMPORTS.value,
                            target_name=tgt,
                            target_qualified_hint=tgt,
                            target_kind_hint="module_or_symbol",
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                        )
                    )
                continue

            if ntype == "class_definition":
                name_node = node.child_by_field_name("name")
                cls_name = (
                    node_text(source_bytes, name_node).strip()
                    or f"<anonymous_class_{node.start_point.row + 1}>"
                )
                cls_qname = f"{scope_qname}.{cls_name}"
                sl, el, sb, eb = line_span(node)
                cls_id = f"cls:{cls_qname}:{sb}"
                body_node = node.child_by_field_name("body")
                sup_node = node.child_by_field_name("superclasses")
                bases: list[str] = []
                if sup_node is not None:
                    for arg in sup_node.named_children:
                        base_txt = normalize_inline_signature(node_text(source_bytes, arg))
                        if base_txt and arg.type != "keyword_argument":
                            bases.append(base_txt)

                cls_header = f"class {cls_name}"
                if bases:
                    cls_header = f"class {cls_name}({', '.join(bases)})"
                entities.append(
                    ParsedEntity(
                        local_id=cls_id,
                        parent_local_id=scope_id,
                        entity_type=CodeEntityType.CLASS.value,
                        name=cls_name,
                        qualified_name=cls_qname,
                        start_line=sl,
                        end_line=el,
                        start_byte=sb,
                        end_byte=eb,
                        signature=cls_header,
                        docstring=_extract_python_docstring(source_bytes, body_node),
                        content_hash=sha256_text(node_text(source_bytes, node)),
                        metadata_json={
                            "decorators": list(pending_decorators),
                            "bases": bases,
                        },
                    )
                )
                for base_name in bases:
                    bsl, bel, bsb, beb = line_span(sup_node or node)
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=cls_id,
                            relationship_type=CodeRelationshipType.EXTENDS.value,
                            target_name=base_name,
                            target_kind_hint="class",
                            start_line=bsl,
                            end_line=bel,
                            start_byte=bsb,
                            end_byte=beb,
                        )
                    )
                if body_node is not None:
                    for child in reversed(body_node.children):
                        stack.append((child, depth + 1, cls_id, cls_qname, True, ()))
                continue

            if ntype == "function_definition":
                name_node = node.child_by_field_name("name")
                fn_name = (
                    node_text(source_bytes, name_node).strip()
                    or f"<anonymous_fn_{node.start_point.row + 1}>"
                )
                fn_qname = f"{scope_qname}.{fn_name}"
                sl, el, sb, eb = line_span(node)
                fn_id = f"fn:{fn_qname}:{sb}"
                body_node = node.child_by_field_name("body")

                if inside_class and fn_name in {"__init__", "__new__"}:
                    etype = CodeEntityType.CONSTRUCTOR.value
                elif inside_class:
                    etype = CodeEntityType.METHOD.value
                else:
                    etype = CodeEntityType.FUNCTION.value

                sig = _extract_python_signature(source_bytes, node, body_node)
                entities.append(
                    ParsedEntity(
                        local_id=fn_id,
                        parent_local_id=scope_id,
                        entity_type=etype,
                        name=fn_name,
                        qualified_name=fn_qname,
                        start_line=sl,
                        end_line=el,
                        start_byte=sb,
                        end_byte=eb,
                        signature=sig,
                        docstring=_extract_python_docstring(source_bytes, body_node),
                        content_hash=sha256_text(node_text(source_bytes, node)),
                        metadata_json={"decorators": list(pending_decorators)},
                    )
                )
                if body_node is not None:
                    for child in reversed(body_node.children):
                        stack.append((child, depth + 1, fn_id, fn_qname, False, ()))
                continue

            if ntype == "call":
                fn_expr = node.child_by_field_name("function")
                target_expr = normalize_inline_signature(node_text(source_bytes, fn_expr))
                if target_expr:
                    sl, el, sb, eb = line_span(node)
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=scope_id,
                            relationship_type=CodeRelationshipType.CALLS.value,
                            target_name=target_expr,
                            target_kind_hint="callable",
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                        )
                    )

            for child in reversed(node.children):
                stack.append((child, depth + 1, scope_id, scope_qname, inside_class, ()))

        return module_qname, entities, hints, diagnostics
