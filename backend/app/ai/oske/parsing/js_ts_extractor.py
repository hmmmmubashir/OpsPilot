"""Tree-sitter JavaScript, TypeScript, and TSX AST extractor."""

from __future__ import annotations

import time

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


def _strip_quotes(raw: str) -> str:
    txt = raw.strip()
    if len(txt) >= 2 and txt[0] in {"'", '"', "`"} and txt[-1] == txt[0]:
        return txt[1:-1]
    return txt


def _extract_js_ts_signature(source_bytes: bytes, node: Node, body_node: Node | None) -> str:
    if body_node is not None and body_node.start_byte > node.start_byte:
        raw = source_bytes[node.start_byte : body_node.start_byte].decode("utf-8", errors="replace")
        return normalize_inline_signature(raw)
    return normalize_inline_signature(node_text(source_bytes, node).split("\n")[0])


def _extract_heritage_clauses(
    source_bytes: bytes,
    class_or_iface_node: Node,
) -> tuple[list[str], list[str]]:
    extends_list: list[str] = []
    implements_list: list[str] = []
    for child in class_or_iface_node.named_children:
        if child.type == "class_heritage":
            for clause in child.named_children:
                if clause.type == "extends_clause":
                    for target in clause.named_children:
                        t = normalize_inline_signature(node_text(source_bytes, target)).split(
                            "<", 1
                        )[0]
                        if t:
                            extends_list.append(t)
                elif clause.type == "implements_clause":
                    for target in clause.named_children:
                        t = normalize_inline_signature(node_text(source_bytes, target)).split(
                            "<", 1
                        )[0]
                        if t:
                            implements_list.append(t)
        elif child.type == "extends_type_clause":
            for target in child.named_children:
                t = normalize_inline_signature(node_text(source_bytes, target)).split("<", 1)[0]
                if t:
                    extends_list.append(t)
        elif child.type == "extends_clause":
            for target in child.named_children:
                t = normalize_inline_signature(node_text(source_bytes, target)).split("<", 1)[0]
                if t:
                    extends_list.append(t)
    return extends_list, implements_list


class JavaScriptTypeScriptASTExtractor:
    """Extracts JS/TS/TSX modules, imports, exports, classes, interfaces, functions, & calls."""

    def __init__(self, *, language_key: str, grammar_package: str) -> None:
        self.language_key = language_key
        self.grammar_package = grammar_package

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
        sl_root, el_root, sb_root, eb_root = line_span(root_node)
        module_id = f"mod:{module_qname}"
        entities.append(
            ParsedEntity(
                local_id=module_id,
                parent_local_id=None,
                entity_type=CodeEntityType.MODULE.value,
                name=module_qname.split(".")[-1],
                qualified_name=module_qname,
                start_line=sl_root,
                end_line=el_root,
                start_byte=sb_root,
                end_byte=eb_root,
                signature=f"module {path}",
                content_hash=sha256_text(node_text(source_bytes, root_node)),
                metadata_json={"path": path},
            )
        )

        # Stack entry: (node, depth, scope_id, scope_qname, exported)
        stack: list[tuple[Node, int, str, str, bool]] = [
            (child, 1, module_id, module_qname, False) for child in reversed(root_node.children)
        ]

        while stack:
            if time.monotonic() > deadline:
                diagnostics.append(
                    ParseDiagnostic(
                        severity="warning",
                        code="parse_timeout_budget_exceeded",
                        message=f"{self.language_key} AST traversal stopped after timeout budget.",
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

            node, depth, scope_id, scope_qname, is_exported = stack.pop()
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

            if ntype == "export_statement":
                sl, el, sb, eb = line_span(node)
                exp_raw = normalize_inline_signature(node_text(source_bytes, node))
                declaration_children = [
                    ch
                    for ch in node.named_children
                    if ch.type
                    in {
                        "class_declaration",
                        "abstract_class_declaration",
                        "function_declaration",
                        "generator_function_declaration",
                        "interface_declaration",
                        "type_alias_declaration",
                        "enum_declaration",
                        "lexical_declaration",
                        "variable_declaration",
                    }
                ]
                if declaration_children:
                    for ch in reversed(declaration_children):
                        stack.append((ch, depth + 1, scope_id, scope_qname, True))
                else:
                    exp_id = f"exp:{sb}:{eb}"
                    entities.append(
                        ParsedEntity(
                            local_id=exp_id,
                            parent_local_id=scope_id,
                            entity_type=CodeEntityType.EXPORT.value,
                            name=exp_raw[:120],
                            qualified_name=f"{scope_qname}.export:{sl}",
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                            signature=exp_raw,
                            content_hash=sha256_text(exp_raw),
                            metadata_json={"exported": True},
                        )
                    )
                    src_node = node.child_by_field_name("source")
                    if src_node is not None:
                        src_mod = _strip_quotes(node_text(source_bytes, src_node))
                        if src_mod:
                            hints.append(
                                ParsedRelationshipHint(
                                    source_local_id=scope_id,
                                    relationship_type=CodeRelationshipType.IMPORTS.value,
                                    target_name=src_mod,
                                    target_qualified_hint=src_mod,
                                    target_kind_hint="module",
                                    start_line=sl,
                                    end_line=el,
                                    start_byte=sb,
                                    end_byte=eb,
                                )
                            )
                continue

            if ntype == "import_statement":
                sl, el, sb, eb = line_span(node)
                imp_raw = normalize_inline_signature(node_text(source_bytes, node))
                src_node = node.child_by_field_name("source")
                src_mod = _strip_quotes(node_text(source_bytes, src_node))
                imp_id = f"imp:{sb}:{eb}"
                entities.append(
                    ParsedEntity(
                        local_id=imp_id,
                        parent_local_id=scope_id,
                        entity_type=CodeEntityType.IMPORT.value,
                        name=src_mod or imp_raw[:160],
                        qualified_name=f"{scope_qname}.import:{sl}",
                        start_line=sl,
                        end_line=el,
                        start_byte=sb,
                        end_byte=eb,
                        signature=imp_raw,
                        content_hash=sha256_text(imp_raw),
                        metadata_json={"source": src_mod},
                    )
                )
                if src_mod:
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=module_id,
                            relationship_type=CodeRelationshipType.IMPORTS.value,
                            target_name=src_mod,
                            target_qualified_hint=src_mod,
                            target_kind_hint="module",
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                        )
                    )
                continue

            if ntype in {"class_declaration", "abstract_class_declaration"}:
                name_node = node.child_by_field_name("name")
                cname = (
                    node_text(source_bytes, name_node).strip()
                    or f"<anonymous_class_{node.start_point.row + 1}>"
                )
                cqname = f"{scope_qname}.{cname}"
                sl, el, sb, eb = line_span(node)
                cid = f"cls:{cqname}:{sb}"
                body_node = node.child_by_field_name("body")
                extends_targets, implements_targets = _extract_heritage_clauses(source_bytes, node)
                entities.append(
                    ParsedEntity(
                        local_id=cid,
                        parent_local_id=scope_id,
                        entity_type=CodeEntityType.CLASS.value,
                        name=cname,
                        qualified_name=cqname,
                        start_line=sl,
                        end_line=el,
                        start_byte=sb,
                        end_byte=eb,
                        signature=_extract_js_ts_signature(source_bytes, node, body_node),
                        content_hash=sha256_text(node_text(source_bytes, node)),
                        metadata_json={
                            "exported": is_exported,
                            "extends": extends_targets,
                            "implements": implements_targets,
                        },
                    )
                )
                for target in extends_targets:
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=cid,
                            relationship_type=CodeRelationshipType.EXTENDS.value,
                            target_name=target,
                            target_kind_hint=CodeEntityType.CLASS.value,
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                        )
                    )
                for target in implements_targets:
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=cid,
                            relationship_type=CodeRelationshipType.IMPLEMENTS.value,
                            target_name=target,
                            target_kind_hint=CodeEntityType.INTERFACE.value,
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                        )
                    )
                if body_node is not None:
                    for ch in reversed(body_node.children):
                        stack.append((ch, depth + 1, cid, cqname, False))
                continue

            if ntype in {"interface_declaration", "type_alias_declaration", "enum_declaration"}:
                name_node = node.child_by_field_name("name")
                tname = (
                    node_text(source_bytes, name_node).strip()
                    or f"<type_{node.start_point.row + 1}>"
                )
                tqname = f"{scope_qname}.{tname}"
                sl, el, sb, eb = line_span(node)
                tid = f"type:{tqname}:{sb}"
                body_node = node.child_by_field_name("body") or node.child_by_field_name("value")
                etype = (
                    CodeEntityType.INTERFACE.value
                    if ntype == "interface_declaration"
                    else (
                        CodeEntityType.TYPE_ALIAS.value
                        if ntype == "type_alias_declaration"
                        else CodeEntityType.ENUM.value
                    )
                )
                extends_targets, _ = _extract_heritage_clauses(source_bytes, node)
                entities.append(
                    ParsedEntity(
                        local_id=tid,
                        parent_local_id=scope_id,
                        entity_type=etype,
                        name=tname,
                        qualified_name=tqname,
                        start_line=sl,
                        end_line=el,
                        start_byte=sb,
                        end_byte=eb,
                        signature=_extract_js_ts_signature(source_bytes, node, body_node),
                        content_hash=sha256_text(node_text(source_bytes, node)),
                        metadata_json={"exported": is_exported, "extends": extends_targets},
                    )
                )
                for target in extends_targets:
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=tid,
                            relationship_type=CodeRelationshipType.EXTENDS.value,
                            target_name=target,
                            target_kind_hint=CodeEntityType.INTERFACE.value,
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                        )
                    )
                # Extract TypeScript type references inside type aliases / interfaces cleanly.
                for ch in reversed(node.children):
                    if ch != name_node:
                        stack.append((ch, depth + 1, tid, tqname, False))
                continue

            if ntype in {
                "function_declaration",
                "generator_function_declaration",
                "method_definition",
            }:
                name_node = node.child_by_field_name("name")
                fname = (
                    node_text(source_bytes, name_node).strip() or f"<fn_{node.start_point.row + 1}>"
                )
                fqname = f"{scope_qname}.{fname}"
                sl, el, sb, eb = line_span(node)
                fid = f"fn:{fqname}:{sb}"
                body_node = node.child_by_field_name("body")
                if ntype == "method_definition":
                    etype = (
                        CodeEntityType.CONSTRUCTOR.value
                        if fname == "constructor"
                        else CodeEntityType.METHOD.value
                    )
                else:
                    etype = CodeEntityType.FUNCTION.value
                entities.append(
                    ParsedEntity(
                        local_id=fid,
                        parent_local_id=scope_id,
                        entity_type=etype,
                        name=fname,
                        qualified_name=fqname,
                        start_line=sl,
                        end_line=el,
                        start_byte=sb,
                        end_byte=eb,
                        signature=_extract_js_ts_signature(source_bytes, node, body_node),
                        content_hash=sha256_text(node_text(source_bytes, node)),
                        metadata_json={"exported": is_exported},
                    )
                )
                if body_node is not None:
                    for ch in reversed(body_node.children):
                        stack.append((ch, depth + 1, fid, fqname, False))
                continue

            if ntype == "variable_declarator":
                name_node = node.child_by_field_name("name")
                val_node = node.child_by_field_name("value")
                if (
                    name_node is not None
                    and val_node is not None
                    and val_node.type
                    in {
                        "arrow_function",
                        "function_expression",
                        "function",
                    }
                ):
                    vname = node_text(source_bytes, name_node).strip()
                    vqname = f"{scope_qname}.{vname}"
                    sl, el, sb, eb = line_span(val_node)
                    fid = f"arrow:{vqname}:{sb}"
                    body_node = val_node.child_by_field_name("body")
                    etype = (
                        CodeEntityType.ARROW_FUNCTION.value
                        if val_node.type == "arrow_function"
                        else CodeEntityType.FUNCTION.value
                    )
                    entities.append(
                        ParsedEntity(
                            local_id=fid,
                            parent_local_id=scope_id,
                            entity_type=etype,
                            name=vname,
                            qualified_name=vqname,
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                            signature=(
                                f"{vname} = "
                                f"{_extract_js_ts_signature(source_bytes, val_node, body_node)}"
                            ),
                            content_hash=sha256_text(node_text(source_bytes, val_node)),
                            metadata_json={"exported": is_exported},
                        )
                    )
                    if body_node is not None:
                        for ch in reversed(body_node.children):
                            stack.append((ch, depth + 1, fid, vqname, False))
                    continue

            if ntype in {"call_expression", "new_expression"}:
                fn_node = node.child_by_field_name("function") or node.child_by_field_name(
                    "constructor"
                )
                target_expr = normalize_inline_signature(node_text(source_bytes, fn_node))
                if target_expr:
                    sl, el, sb, eb = line_span(node)
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=scope_id,
                            relationship_type=CodeRelationshipType.CALLS.value,
                            target_name=target_expr,
                            target_kind_hint=(
                                "constructor" if ntype == "new_expression" else "callable"
                            ),
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                        )
                    )
            elif ntype == "type_identifier" and scope_id != module_id:
                tref = node_text(source_bytes, node).strip()
                if tref:
                    sl, el, sb, eb = line_span(node)
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=scope_id,
                            relationship_type=CodeRelationshipType.REFERENCES.value,
                            target_name=tref,
                            target_kind_hint="type",
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                        )
                    )

            for ch in reversed(node.children):
                stack.append((ch, depth + 1, scope_id, scope_qname, False))

        return module_qname, entities, hints, diagnostics
