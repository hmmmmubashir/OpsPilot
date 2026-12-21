"""Tree-sitter Java AST extractor supporting classes, interfaces, enums, records, and overloads."""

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


def _split_top_level_types(raw_list: str) -> list[str]:
    """Split comma-separated Java type list respecting generic angle brackets."""
    items: list[str] = []
    depth = 0
    buf: list[str] = []
    for ch in raw_list:
        if ch == "<":
            depth += 1
        elif ch == ">" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            token = "".join(buf).strip()
            if token:
                items.append(token)
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return [item.split("<", 1)[0].strip() for item in items if item.strip()]


def _extract_param_types(source_bytes: bytes, params_node: Node | None) -> list[str]:
    """Build ordered parameter-type list so overloaded Java methods stay distinct."""
    if params_node is None:
        return []
    param_types: list[str] = []
    for child in params_node.named_children:
        if child.type in {"formal_parameter", "spread_parameter"}:
            t_node = child.child_by_field_name("type")
            if t_node is not None:
                raw_t = normalize_inline_signature(node_text(source_bytes, t_node))
                if child.type == "spread_parameter":
                    raw_t = f"{raw_t}..."
                param_types.append(raw_t)
            else:
                text = normalize_inline_signature(node_text(source_bytes, child))
                param_types.append(text.split()[0] if text else "Object")
        elif child.type == "receiver_parameter":
            continue
    return param_types


def _preceding_java_javadoc(source_bytes: bytes, node: Node) -> str | None:
    prev = node.prev_named_sibling
    if prev is not None and prev.type == "block_comment":
        raw = node_text(source_bytes, prev).strip()
        if raw.startswith("/**") and raw.endswith("*/"):
            return raw[3:-2].strip() or None
    return None


class JavaASTExtractor:
    """Extracts Java packages, types, overloaded methods, constructors, inheritance, and calls."""

    language_key = "java"
    grammar_package = "tree-sitter-java"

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

        package_name: str | None = None
        package_scope_id: str | None = None
        for child in root_node.named_children:
            if child.type == "package_declaration":
                pkg_raw = normalize_inline_signature(node_text(source_bytes, child))
                pkg_clean = pkg_raw.removeprefix("package").rstrip(";").strip()
                if pkg_clean:
                    package_name = pkg_clean
                    sl, el, sb, eb = line_span(child)
                    package_scope_id = f"pkg:{pkg_clean}"
                    entities.append(
                        ParsedEntity(
                            local_id=package_scope_id,
                            parent_local_id=None,
                            entity_type=CodeEntityType.PACKAGE.value,
                            name=pkg_clean,
                            qualified_name=pkg_clean,
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                            signature=pkg_raw,
                            content_hash=sha256_text(pkg_raw),
                            metadata_json={"path": path},
                        )
                    )
                break

        base_qname = package_name or module_name_from_path(path)
        sl_root, el_root, sb_root, eb_root = line_span(root_node)
        file_scope_id = f"file:{path}"
        file_name = path.rsplit("/", 1)[-1]
        entities.append(
            ParsedEntity(
                local_id=file_scope_id,
                parent_local_id=package_scope_id,
                entity_type=CodeEntityType.FILE.value,
                name=file_name,
                qualified_name=f"{base_qname}::{file_name}" if package_name else base_qname,
                start_line=sl_root,
                end_line=el_root,
                start_byte=sb_root,
                end_byte=eb_root,
                signature=f"file {path}",
                content_hash=sha256_text(node_text(source_bytes, root_node)),
                metadata_json={"package": package_name},
            )
        )

        # Stack entry: (node, depth, scope_id, scope_qname)
        stack: list[tuple[Node, int, str, str]] = [
            (child, 1, file_scope_id, base_qname) for child in reversed(root_node.children)
        ]

        _TYPE_NODE_MAP = {
            "class_declaration": CodeEntityType.CLASS.value,
            "interface_declaration": CodeEntityType.INTERFACE.value,
            "enum_declaration": CodeEntityType.ENUM.value,
            "record_declaration": CodeEntityType.RECORD.value,
        }

        while stack:
            if time.monotonic() > deadline:
                diagnostics.append(
                    ParseDiagnostic(
                        severity="warning",
                        code="parse_timeout_budget_exceeded",
                        message="Java AST traversal stopped after timeout budget.",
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

            node, depth, scope_id, scope_qname = stack.pop()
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
            if ntype == "package_declaration":
                continue

            if ntype == "import_declaration":
                imp_raw = normalize_inline_signature(node_text(source_bytes, node))
                imp_target = (
                    imp_raw.removeprefix("import")
                    .strip()
                    .removeprefix("static")
                    .rstrip(";")
                    .strip()
                )
                sl, el, sb, eb = line_span(node)
                imp_id = f"imp:{sb}:{eb}"
                entities.append(
                    ParsedEntity(
                        local_id=imp_id,
                        parent_local_id=scope_id,
                        entity_type=CodeEntityType.IMPORT.value,
                        name=imp_target or imp_raw,
                        qualified_name=f"{scope_qname}.import:{sl}",
                        start_line=sl,
                        end_line=el,
                        start_byte=sb,
                        end_byte=eb,
                        signature=imp_raw,
                        content_hash=sha256_text(imp_raw),
                        metadata_json={"target": imp_target},
                    )
                )
                if imp_target:
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=file_scope_id,
                            relationship_type=CodeRelationshipType.IMPORTS.value,
                            target_name=imp_target,
                            target_qualified_hint=imp_target,
                            target_kind_hint="type_or_package",
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                        )
                    )
                continue

            if ntype in _TYPE_NODE_MAP:
                etype = _TYPE_NODE_MAP[ntype]
                name_node = node.child_by_field_name("name")
                tname = (
                    node_text(source_bytes, name_node).strip()
                    or f"<anonymous_{etype}_{node.start_point.row + 1}>"
                )
                tqname = f"{scope_qname}.{tname}"
                sl, el, sb, eb = line_span(node)
                tid = f"type:{tqname}:{sb}"

                body_node = node.child_by_field_name("body")
                header_text = (
                    source_bytes[sb : body_node.start_byte].decode("utf-8", errors="replace")
                    if body_node is not None and body_node.start_byte > sb
                    else node_text(source_bytes, node).split("{", 1)[0]
                )
                sig = normalize_inline_signature(header_text)

                extends_targets: list[str] = []
                implements_targets: list[str] = []
                for child in node.named_children:
                    if child.type == "superclass":
                        raw = normalize_inline_signature(node_text(source_bytes, child))
                        extends_targets.extend(
                            _split_top_level_types(raw.removeprefix("extends").strip())
                        )
                    elif child.type == "extends_interfaces":
                        raw = normalize_inline_signature(node_text(source_bytes, child))
                        extends_targets.extend(
                            _split_top_level_types(raw.removeprefix("extends").strip())
                        )
                    elif child.type == "super_interfaces":
                        raw = normalize_inline_signature(node_text(source_bytes, child))
                        implements_targets.extend(
                            _split_top_level_types(raw.removeprefix("implements").strip())
                        )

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
                        signature=sig,
                        docstring=_preceding_java_javadoc(source_bytes, node),
                        content_hash=sha256_text(node_text(source_bytes, node)),
                        metadata_json={
                            "extends": extends_targets,
                            "implements": implements_targets,
                        },
                    )
                )
                for target in extends_targets:
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=tid,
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
                            source_local_id=tid,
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
                    for child in reversed(body_node.children):
                        stack.append((child, depth + 1, tid, tqname))
                continue

            if ntype in {"method_declaration", "constructor_declaration"}:
                name_node = node.child_by_field_name("name")
                mname = (
                    node_text(source_bytes, name_node).strip()
                    or f"<member_{node.start_point.row + 1}>"
                )
                params_node = node.child_by_field_name("parameters")
                param_types = _extract_param_types(source_bytes, params_node)
                param_sig = ", ".join(param_types)
                mqname = f"{scope_qname}.{mname}"
                sl, el, sb, eb = line_span(node)
                mid = f"mth:{mqname}({param_sig}):{sb}"
                body_node = node.child_by_field_name("body")

                if body_node is not None and body_node.start_byte > sb:
                    sig_raw = source_bytes[sb : body_node.start_byte].decode(
                        "utf-8", errors="replace"
                    )
                else:
                    sig_raw = node_text(source_bytes, node).rstrip(";").strip()
                sig = normalize_inline_signature(sig_raw)

                etype = (
                    CodeEntityType.CONSTRUCTOR.value
                    if ntype == "constructor_declaration"
                    else CodeEntityType.METHOD.value
                )
                meta: dict[str, Any] = {
                    "parameter_types": param_types,
                    "overload_signature": f"{mname}({param_sig})",
                }
                entities.append(
                    ParsedEntity(
                        local_id=mid,
                        parent_local_id=scope_id,
                        entity_type=etype,
                        name=mname,
                        qualified_name=mqname,
                        start_line=sl,
                        end_line=el,
                        start_byte=sb,
                        end_byte=eb,
                        signature=sig,
                        docstring=_preceding_java_javadoc(source_bytes, node),
                        content_hash=sha256_text(node_text(source_bytes, node)),
                        metadata_json=meta,
                    )
                )
                if body_node is not None:
                    for child in reversed(body_node.children):
                        stack.append((child, depth + 1, mid, mqname))
                continue

            if ntype == "method_invocation":
                m_node = node.child_by_field_name("name")
                obj_node = node.child_by_field_name("object")
                m_name = node_text(source_bytes, m_node).strip()
                obj_name = normalize_inline_signature(node_text(source_bytes, obj_node))
                if m_name:
                    full_call = f"{obj_name}.{m_name}" if obj_name else m_name
                    sl, el, sb, eb = line_span(node)
                    args_node = node.child_by_field_name("arguments")
                    arg_count = args_node.named_child_count if args_node is not None else None
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=scope_id,
                            relationship_type=CodeRelationshipType.CALLS.value,
                            target_name=full_call,
                            target_kind_hint="method",
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                            metadata_json={"arg_count": arg_count} if arg_count is not None else {},
                        )
                    )
            elif ntype == "object_creation_expression":
                type_node = node.child_by_field_name("type")
                cname = normalize_inline_signature(node_text(source_bytes, type_node))
                cname = cname.split("<", 1)[0].strip()
                if cname:
                    sl, el, sb, eb = line_span(node)
                    hints.append(
                        ParsedRelationshipHint(
                            source_local_id=scope_id,
                            relationship_type=CodeRelationshipType.CALLS.value,
                            target_name=cname,
                            target_kind_hint="constructor",
                            start_line=sl,
                            end_line=el,
                            start_byte=sb,
                            end_byte=eb,
                        )
                    )

            for child in reversed(node.children):
                stack.append((child, depth + 1, scope_id, scope_qname))

        return package_name, entities, hints, diagnostics
