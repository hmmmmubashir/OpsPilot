"""Cross-file OSKE hierarchy builder and conservative static/heuristic edge resolver."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from app.ai.oske.parsing.base import ParsedEntity, ParseFileResult
from app.models.document import DocumentVersion
from app.models.oske import (
    CodeEntity,
    CodeEntityType,
    CodeRelationship,
    CodeRelationshipType,
    RelationshipProvenance,
    RelationshipResolutionStatus,
    RepositorySnapshotFile,
)

_IGNORED_UNRESOLVED_BUILTINS: frozenset[str] = frozenset(
    {
        "print",
        "len",
        "str",
        "int",
        "float",
        "bool",
        "list",
        "dict",
        "set",
        "tuple",
        "range",
        "enumerate",
        "zip",
        "isinstance",
        "issubclass",
        "super",
        "getattr",
        "setattr",
        "hasattr",
        "open",
        "ValueError",
        "TypeError",
        "RuntimeError",
        "KeyError",
        "Exception",
        "console.log",
        "console.error",
        "console.warn",
        "parseInt",
        "parseFloat",
        "Number",
        "String",
        "Boolean",
        "Array",
        "Object",
        "Promise",
        "Error",
        "System.out.println",
        "toString",
        "equals",
        "hashCode",
    }
)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()


def _deterministic_entity_id(analysis_run_id: uuid.UUID, fingerprint: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"oske-entity:{analysis_run_id}:{fingerprint}")


def _entity_fingerprint(
    *,
    entity_type: str,
    qualified_name: str,
    path: str,
    start_line: int | None,
    end_line: int | None,
    start_byte: int | None,
    end_byte: int | None,
    signature: str | None,
) -> str:
    raw = "|".join(
        [
            entity_type,
            qualified_name,
            path,
            str(start_line if start_line is not None else -1),
            str(end_line if end_line is not None else -1),
            str(start_byte if start_byte is not None else -1),
            str(end_byte if end_byte is not None else -1),
            signature or "",
        ]
    )
    return _sha256(raw)


def _relationship_fingerprint(
    *,
    source_entity_id: uuid.UUID,
    target_entity_id: uuid.UUID | None,
    relationship_type: str,
    target_name: str,
    start_line: int | None,
    start_byte: int | None,
) -> str:
    raw = "|".join(
        [
            str(source_entity_id),
            str(target_entity_id) if target_entity_id is not None else "NULL",
            relationship_type,
            target_name,
            str(start_line if start_line is not None else -1),
            str(start_byte if start_byte is not None else -1),
        ]
    )
    return _sha256(raw)


def _normalize_relative_js_path(from_file: str, import_specifier: str) -> list[str]:
    """Generate normalized repository-relative candidate file paths for `./` or `../` imports."""
    if not import_specifier.startswith("."):
        return []
    base_dir = PurePosixPath(from_file).parent
    raw_parts = list((base_dir / import_specifier).parts)
    resolved_parts: list[str] = []
    for part in raw_parts:
        if part in {"", "."}:
            continue
        if part == "..":
            if resolved_parts:
                resolved_parts.pop()
            else:
                return []
        else:
            resolved_parts.append(part)
    stem = "/".join(resolved_parts)
    if not stem:
        return []
    candidates = [stem]
    for ext in (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs"):
        candidates.append(f"{stem}{ext}")
    for ext in (".ts", ".tsx", ".js", ".jsx"):
        candidates.append(f"{stem}/index{ext}")
    return candidates


@dataclass(frozen=True, slots=True)
class SnapshotFileParseInput:
    """Verified manifest file + parsed AST output fed into graph assembly."""

    manifest_file: RepositorySnapshotFile
    version: DocumentVersion
    parse_result: ParseFileResult | None


@dataclass(frozen=True, slots=True)
class ResolvedOSKEGraph:
    """Complete deterministic entity and relationship graph ready for persistence."""

    entities: list[CodeEntity]
    relationships: list[CodeRelationship]


def build_oske_graph(
    *,
    organization_id: uuid.UUID,
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    repository_full_name: str,
    snapshot_id: uuid.UUID,
    analysis_run_id: uuid.UUID,
    file_inputs: list[SnapshotFileParseInput],
) -> ResolvedOSKEGraph:
    """Assemble hierarchical entities and conservative static/heuristic relationships."""
    entities: list[CodeEntity] = []
    used_entity_fingerprints: set[str] = set()

    def _add_entity(
        *,
        parent_entity_id: uuid.UUID | None,
        source_document_version_id: uuid.UUID | None,
        entity_type: str,
        name: str,
        qualified_name: str,
        path: str,
        language: str | None,
        start_line: int | None,
        end_line: int | None,
        start_byte: int | None,
        end_byte: int | None,
        signature: str | None,
        docstring: str | None,
        content_hash: str | None,
        metadata_json: dict[str, Any] | None = None,
    ) -> CodeEntity:
        fp = _entity_fingerprint(
            entity_type=entity_type,
            qualified_name=qualified_name,
            path=path,
            start_line=start_line,
            end_line=end_line,
            start_byte=start_byte,
            end_byte=end_byte,
            signature=signature,
        )
        # Ensure rare duplicate synthetic fingerprints stay distinct safely.
        salt = 1
        while fp in used_entity_fingerprints:
            fp = _sha256(f"{fp}:dup:{salt}")
            salt += 1
        used_entity_fingerprints.add(fp)

        eid = _deterministic_entity_id(analysis_run_id, fp)
        model = CodeEntity(
            id=eid,
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            snapshot_id=snapshot_id,
            analysis_run_id=analysis_run_id,
            parent_entity_id=parent_entity_id,
            source_document_version_id=source_document_version_id,
            entity_type=entity_type,
            name=name[:512],
            qualified_name=qualified_name[:1024],
            entity_fingerprint=fp,
            path=path[:1024],
            language=language,
            start_line=start_line,
            end_line=end_line,
            start_byte=start_byte,
            end_byte=end_byte,
            signature=signature,
            docstring=docstring,
            content_hash=content_hash,
            metadata_json=metadata_json or {},
        )
        entities.append(model)
        return model

    # 1. Root repository node
    repo_entity = _add_entity(
        parent_entity_id=None,
        source_document_version_id=None,
        entity_type=CodeEntityType.REPOSITORY.value,
        name=repository_full_name,
        qualified_name=repository_full_name,
        path="/",
        language=None,
        start_line=None,
        end_line=None,
        start_byte=None,
        end_byte=None,
        signature=f"repository {repository_full_name}",
        docstring=None,
        content_hash=None,
        metadata_json={"snapshot_id": str(snapshot_id)},
    )

    # 2. Directory hierarchy in ascending path depth (guarantees parent exists first)
    dir_entities: dict[str, CodeEntity] = {}
    all_dir_paths: set[str] = set()
    for item in file_inputs:
        parts = PurePosixPath(item.manifest_file.file_path).parts[:-1]
        cur = ""
        for part in parts:
            cur = f"{cur}/{part}" if cur else part
            all_dir_paths.add(cur)

    for dir_path in sorted(all_dir_paths, key=lambda p: (p.count("/"), p)):
        parent_dir = str(PurePosixPath(dir_path).parent)
        parent_id = (
            dir_entities[parent_dir].id
            if parent_dir not in {".", ""} and parent_dir in dir_entities
            else repo_entity.id
        )
        dir_name = PurePosixPath(dir_path).name
        dir_entities[dir_path] = _add_entity(
            parent_entity_id=parent_id,
            source_document_version_id=None,
            entity_type=CodeEntityType.DIRECTORY.value,
            name=dir_name,
            qualified_name=dir_path,
            path=dir_path,
            language=None,
            start_line=None,
            end_line=None,
            start_byte=None,
            end_byte=None,
            signature=f"dir {dir_path}",
            docstring=None,
            content_hash=None,
        )

    # 3. File entities & AST entities in preorder (parent-before-child)
    files_by_path: dict[str, CodeEntity] = {}
    modules_by_qname: dict[str, CodeEntity] = {}
    packages_by_name: dict[str, CodeEntity] = {}
    types_by_qname: dict[str, list[CodeEntity]] = {}
    types_by_short: dict[str, list[CodeEntity]] = {}
    callables_by_qname: dict[str, list[CodeEntity]] = {}
    callables_by_short: dict[str, list[CodeEntity]] = {}
    methods_by_class: dict[tuple[uuid.UUID, str], list[CodeEntity]] = {}
    entity_path_by_id: dict[uuid.UUID, str] = {}
    parsed_local_maps: list[
        tuple[
            SnapshotFileParseInput,
            CodeEntity,
            dict[str, CodeEntity],
        ]
    ] = []

    _TYPE_KINDS = {
        CodeEntityType.CLASS.value,
        CodeEntityType.INTERFACE.value,
        CodeEntityType.ENUM.value,
        CodeEntityType.RECORD.value,
        CodeEntityType.TYPE_ALIAS.value,
    }
    _CALLABLE_KINDS = {
        CodeEntityType.FUNCTION.value,
        CodeEntityType.METHOD.value,
        CodeEntityType.CONSTRUCTOR.value,
        CodeEntityType.ARROW_FUNCTION.value,
    }

    for item in sorted(file_inputs, key=lambda x: x.manifest_file.file_path):
        fpath = item.manifest_file.file_path
        parent_dir = str(PurePosixPath(fpath).parent)
        parent_id = (
            dir_entities[parent_dir].id
            if parent_dir not in {".", ""} and parent_dir in dir_entities
            else repo_entity.id
        )
        lang = (
            item.parse_result.language
            if item.parse_result is not None and item.parse_result.language
            else item.manifest_file.language
        )
        line_cnt = item.version.line_count
        file_entity = _add_entity(
            parent_entity_id=parent_id,
            source_document_version_id=item.manifest_file.document_version_id,
            entity_type=CodeEntityType.FILE.value,
            name=PurePosixPath(fpath).name,
            qualified_name=fpath,
            path=fpath,
            language=lang,
            start_line=1 if line_cnt and line_cnt >= 1 else None,
            end_line=line_cnt if line_cnt and line_cnt >= 1 else None,
            start_byte=None,
            end_byte=None,
            signature=f"file {fpath}",
            docstring=None,
            content_hash=item.version.content_hash,
            metadata_json={"git_blob_sha": item.manifest_file.git_blob_sha},
        )
        files_by_path[fpath] = file_entity
        entity_path_by_id[file_entity.id] = fpath

        if item.parse_result is None or not item.parse_result.entities:
            continue

        local_to_entity: dict[str, CodeEntity] = {}
        for parsed_ent in item.parse_result.entities:
            assert isinstance(parsed_ent, ParsedEntity)
            resolved_parent_id = (
                local_to_entity[parsed_ent.parent_local_id].id
                if parsed_ent.parent_local_id is not None
                and parsed_ent.parent_local_id in local_to_entity
                else file_entity.id
            )
            created = _add_entity(
                parent_entity_id=resolved_parent_id,
                source_document_version_id=item.manifest_file.document_version_id,
                entity_type=parsed_ent.entity_type,
                name=parsed_ent.name,
                qualified_name=parsed_ent.qualified_name,
                path=fpath,
                language=lang,
                start_line=parsed_ent.start_line,
                end_line=parsed_ent.end_line,
                start_byte=parsed_ent.start_byte,
                end_byte=parsed_ent.end_byte,
                signature=parsed_ent.signature,
                docstring=parsed_ent.docstring,
                content_hash=parsed_ent.content_hash,
                metadata_json=parsed_ent.metadata_json,
            )
            local_to_entity[parsed_ent.local_id] = created
            entity_path_by_id[created.id] = fpath

            if created.entity_type == CodeEntityType.MODULE.value:
                modules_by_qname.setdefault(created.qualified_name, created)
            elif created.entity_type == CodeEntityType.PACKAGE.value:
                packages_by_name.setdefault(created.qualified_name, created)
            elif created.entity_type in _TYPE_KINDS:
                types_by_qname.setdefault(created.qualified_name, []).append(created)
                types_by_short.setdefault(created.name, []).append(created)
            elif created.entity_type in _CALLABLE_KINDS:
                callables_by_qname.setdefault(created.qualified_name, []).append(created)
                callables_by_short.setdefault(created.name, []).append(created)
                if resolved_parent_id in {
                    ent.id for ent in local_to_entity.values() if ent.entity_type in _TYPE_KINDS
                }:
                    methods_by_class.setdefault((resolved_parent_id, created.name), []).append(
                        created
                    )

        parsed_local_maps.append((item, file_entity, local_to_entity))

    # Build quick entity lookup by ID
    entity_by_id: dict[uuid.UUID, CodeEntity] = {e.id: e for e in entities}

    # 4. Resolve imports per file first so EXTENDS/IMPLEMENTS/CALLS can use explicit import scope
    resolved_imports_by_file: dict[str, dict[str, list[CodeEntity]]] = {}
    relationships: list[CodeRelationship] = []
    seen_rel_fps: set[str] = set()
    file_depends_edges: set[tuple[uuid.UUID, uuid.UUID, str, str]] = set()

    def _add_relationship(
        *,
        source_entity: CodeEntity,
        target_entity: CodeEntity | None,
        relationship_type: str,
        target_name: str,
        source_path: str,
        start_line: int | None,
        end_line: int | None,
        start_byte: int | None,
        end_byte: int | None,
        resolution_status: str,
        resolution_provenance: str,
        metadata_json: dict[str, Any] | None = None,
    ) -> None:
        fp = _relationship_fingerprint(
            source_entity_id=source_entity.id,
            target_entity_id=target_entity.id if target_entity is not None else None,
            relationship_type=relationship_type,
            target_name=target_name,
            start_line=start_line,
            start_byte=start_byte,
        )
        if fp in seen_rel_fps:
            return
        seen_rel_fps.add(fp)
        relationships.append(
            CodeRelationship(
                organization_id=organization_id,
                project_id=project_id,
                repository_id=repository_id,
                snapshot_id=snapshot_id,
                analysis_run_id=analysis_run_id,
                source_entity_id=source_entity.id,
                target_entity_id=target_entity.id if target_entity is not None else None,
                relationship_type=relationship_type,
                relationship_fingerprint=fp,
                target_name=target_name[:1024],
                source_path=source_path[:1024],
                start_line=start_line,
                end_line=end_line,
                start_byte=start_byte,
                end_byte=end_byte,
                resolution_status=resolution_status,
                resolution_provenance=resolution_provenance,
                metadata_json=metadata_json or {},
            )
        )
        if target_entity is not None:
            tgt_path = entity_path_by_id.get(target_entity.id)
            src_file = files_by_path.get(source_path)
            tgt_file = files_by_path.get(tgt_path) if tgt_path else None
            if (
                src_file is not None
                and tgt_file is not None
                and src_file.id != tgt_file.id
                and relationship_type != CodeRelationshipType.DEPENDS_ON.value
            ):
                file_depends_edges.add(
                    (src_file.id, tgt_file.id, tgt_file.path, resolution_provenance)
                )

    def _resolve_import_target(
        source_file_path: str,
        target_name: str,
        lang: str | None,
    ) -> tuple[CodeEntity | None, str, str, dict[str, Any]]:
        # JS/TS relative module path
        if lang in {"javascript", "typescript", "tsx"} and target_name.startswith("."):
            for candidate in _normalize_relative_js_path(source_file_path, target_name):
                file_ent = files_by_path.get(candidate)
                if file_ent is not None:
                    # Prefer module entity inside that file if present.
                    mod_q = next(
                        (
                            m
                            for m in modules_by_qname.values()
                            if m.path == candidate and m.parent_entity_id == file_ent.id
                        ),
                        None,
                    )
                    return (
                        mod_q or file_ent,
                        RelationshipResolutionStatus.RESOLVED.value,
                        RelationshipProvenance.STATICALLY_RESOLVED.value,
                        {},
                    )

        # Dotted module or qualified symbol (Python / Java)
        if target_name in modules_by_qname:
            return (
                modules_by_qname[target_name],
                RelationshipResolutionStatus.RESOLVED.value,
                RelationshipProvenance.STATICALLY_RESOLVED.value,
                {},
            )
        type_matches = types_by_qname.get(target_name, [])
        if len(type_matches) == 1:
            return (
                type_matches[0],
                RelationshipResolutionStatus.RESOLVED.value,
                RelationshipProvenance.STATICALLY_RESOLVED.value,
                {},
            )
        call_matches = callables_by_qname.get(target_name, [])
        if len(call_matches) == 1:
            return (
                call_matches[0],
                RelationshipResolutionStatus.RESOLVED.value,
                RelationshipProvenance.STATICALLY_RESOLVED.value,
                {},
            )
        if len(call_matches) > 1:
            return (
                None,
                RelationshipResolutionStatus.AMBIGUOUS.value,
                RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                {"candidate_count": len(call_matches)},
            )
        if target_name.endswith(".*"):
            pkg_key = target_name[:-2]
            if pkg_key in packages_by_name:
                return (
                    packages_by_name[pkg_key],
                    RelationshipResolutionStatus.RESOLVED.value,
                    RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                    {"wildcard": True},
                )
        return (
            None,
            RelationshipResolutionStatus.UNRESOLVED.value,
            RelationshipProvenance.UNRESOLVED.value,
            {},
        )

    # First pass: resolve IMPORTS and build file-level imported symbol lookup
    for item, _file_entity, local_map in parsed_local_maps:
        assert item.parse_result is not None
        fpath = item.manifest_file.file_path
        lang = item.parse_result.language
        import_map = resolved_imports_by_file.setdefault(fpath, {})

        for hint in item.parse_result.relationship_hints:
            if hint.relationship_type != CodeRelationshipType.IMPORTS.value:
                continue
            src_ent = local_map.get(hint.source_local_id)
            if src_ent is None:
                continue
            target_ent, res_status, res_prov, meta = _resolve_import_target(
                fpath, hint.target_name, lang
            )
            _add_relationship(
                source_entity=src_ent,
                target_entity=target_ent,
                relationship_type=hint.relationship_type,
                target_name=hint.target_name,
                source_path=fpath,
                start_line=hint.start_line,
                end_line=hint.end_line,
                start_byte=hint.start_byte,
                end_byte=hint.end_byte,
                resolution_status=res_status,
                resolution_provenance=res_prov,
                metadata_json=meta,
            )
            if target_ent is not None:
                short = hint.target_name.split(".")[-1].split("/")[-1]
                bucket = import_map.setdefault(short, [])
                if all(existing.id != target_ent.id for existing in bucket):
                    bucket.append(target_ent)
                if target_ent.entity_type in {
                    CodeEntityType.FILE.value,
                    CodeEntityType.MODULE.value,
                }:
                    # Index top-level types/callables exported from imported module
                    imported_path = target_ent.path
                    for ent in entities:
                        if ent.path == imported_path and ent.entity_type in (
                            _TYPE_KINDS | _CALLABLE_KINDS
                        ):
                            exp_bucket = import_map.setdefault(ent.name, [])
                            if all(existing.id != ent.id for existing in exp_bucket):
                                exp_bucket.append(ent)

    def _enclosing_class(ent: CodeEntity) -> CodeEntity | None:
        cur_parent = ent.parent_entity_id
        for _ in range(16):
            if cur_parent is None:
                return None
            parent = entity_by_id.get(cur_parent)
            if parent is None:
                return None
            if parent.entity_type in _TYPE_KINDS:
                return parent
            cur_parent = parent.parent_entity_id
        return None

    def _resolve_type_target(
        source_ent: CodeEntity,
        fpath: str,
        target_name: str,
    ) -> tuple[CodeEntity | None, str, str, dict[str, Any]]:
        clean = target_name.split(".")[-1].strip()
        if not clean or clean in _IGNORED_UNRESOLVED_BUILTINS:
            return (
                None,
                RelationshipResolutionStatus.UNRESOLVED.value,
                RelationshipProvenance.UNRESOLVED.value,
                {},
            )

        # 1. Qualified match
        if target_name in types_by_qname and len(types_by_qname[target_name]) == 1:
            return (
                types_by_qname[target_name][0],
                RelationshipResolutionStatus.RESOLVED.value,
                RelationshipProvenance.STATICALLY_RESOLVED.value,
                {},
            )
        # 2. Same file match
        same_file = [c for c in types_by_short.get(clean, []) if c.path == fpath]
        if len(same_file) == 1:
            return (
                same_file[0],
                RelationshipResolutionStatus.RESOLVED.value,
                RelationshipProvenance.STATICALLY_RESOLVED.value,
                {},
            )
        # 3. Imported match in same file
        imported_matches = [
            c
            for c in resolved_imports_by_file.get(fpath, {}).get(clean, [])
            if c.entity_type in _TYPE_KINDS
        ]
        if len(imported_matches) == 1:
            return (
                imported_matches[0],
                RelationshipResolutionStatus.RESOLVED.value,
                RelationshipProvenance.STATICALLY_RESOLVED.value,
                {},
            )
        if len(imported_matches) > 1:
            return (
                None,
                RelationshipResolutionStatus.AMBIGUOUS.value,
                RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                {"candidate_count": len(imported_matches)},
            )
        # 4. Repo-wide heuristic match if strictly unique
        repo_matches = types_by_short.get(clean, [])
        if len(repo_matches) == 1:
            return (
                repo_matches[0],
                RelationshipResolutionStatus.RESOLVED.value,
                RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                {},
            )
        if len(repo_matches) > 1:
            return (
                None,
                RelationshipResolutionStatus.AMBIGUOUS.value,
                RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                {"candidate_count": len(repo_matches)},
            )
        return (
            None,
            RelationshipResolutionStatus.UNRESOLVED.value,
            RelationshipProvenance.UNRESOLVED.value,
            {},
        )

    def _resolve_call_target(
        source_ent: CodeEntity,
        fpath: str,
        target_name: str,
        kind_hint: str | None,
    ) -> tuple[CodeEntity | None, str, str, dict[str, Any]]:
        if not target_name or target_name in _IGNORED_UNRESOLVED_BUILTINS:
            return (
                None,
                RelationshipResolutionStatus.UNRESOLVED.value,
                RelationshipProvenance.UNRESOLVED.value,
                {},
            )

        # Constructor call (`new Foo(...)`)
        if kind_hint == "constructor":
            type_ent, t_stat, t_prov, t_meta = _resolve_type_target(source_ent, fpath, target_name)
            if type_ent is not None:
                ctors = [
                    m
                    for m in methods_by_class.get((type_ent.id, type_ent.name), [])
                    + methods_by_class.get((type_ent.id, "constructor"), [])
                    + methods_by_class.get((type_ent.id, "__init__"), [])
                    if m.entity_type == CodeEntityType.CONSTRUCTOR.value
                ]
                if len(ctors) == 1:
                    return ctors[0], t_stat, t_prov, t_meta
                if len(ctors) > 1:
                    return (
                        None,
                        RelationshipResolutionStatus.AMBIGUOUS.value,
                        RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                        {"candidate_count": len(ctors)},
                    )
                return type_ent, t_stat, t_prov, t_meta
            return type_ent, t_stat, t_prov, t_meta

        # Explicit `self.method` / `this.method` or qualified `obj.method`
        if "." in target_name:
            recv, member = target_name.rsplit(".", 1)
            if recv in {"self", "this"}:
                cls_ent = _enclosing_class(source_ent)
                if cls_ent is not None:
                    cands = methods_by_class.get((cls_ent.id, member), [])
                    if len(cands) == 1:
                        return (
                            cands[0],
                            RelationshipResolutionStatus.RESOLVED.value,
                            RelationshipProvenance.STATICALLY_RESOLVED.value,
                            {},
                        )
                    if len(cands) > 1:
                        # Preserve ambiguity across Java overloads.
                        return (
                            None,
                            RelationshipResolutionStatus.AMBIGUOUS.value,
                            RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                            {"candidate_count": len(cands)},
                        )
            # Check imported module `mod.fn`
            imported_mods = [
                m
                for m in resolved_imports_by_file.get(fpath, {}).get(recv, [])
                if m.entity_type in {CodeEntityType.FILE.value, CodeEntityType.MODULE.value}
            ]
            if len(imported_mods) == 1:
                mod_path = imported_mods[0].path
                cands = [c for c in callables_by_short.get(member, []) if c.path == mod_path]
                if len(cands) == 1:
                    return (
                        cands[0],
                        RelationshipResolutionStatus.RESOLVED.value,
                        RelationshipProvenance.STATICALLY_RESOLVED.value,
                        {},
                    )
                if len(cands) > 1:
                    return (
                        None,
                        RelationshipResolutionStatus.AMBIGUOUS.value,
                        RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                        {"candidate_count": len(cands)},
                    )
            return (
                None,
                RelationshipResolutionStatus.UNRESOLVED.value,
                RelationshipProvenance.UNRESOLVED.value,
                {},
            )

        # Unqualified call (`foo(...)`)
        # 1. Enclosing class method without explicit this (Java implicit this)
        cls_ent = _enclosing_class(source_ent)
        if cls_ent is not None:
            cls_methods = methods_by_class.get((cls_ent.id, target_name), [])
            if len(cls_methods) == 1:
                return (
                    cls_methods[0],
                    RelationshipResolutionStatus.RESOLVED.value,
                    RelationshipProvenance.STATICALLY_RESOLVED.value,
                    {},
                )
            if len(cls_methods) > 1:
                return (
                    None,
                    RelationshipResolutionStatus.AMBIGUOUS.value,
                    RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                    {"candidate_count": len(cls_methods)},
                )

        # 2. Same-file callable
        same_file = [c for c in callables_by_short.get(target_name, []) if c.path == fpath]
        if len(same_file) == 1:
            return (
                same_file[0],
                RelationshipResolutionStatus.RESOLVED.value,
                RelationshipProvenance.STATICALLY_RESOLVED.value,
                {},
            )
        if len(same_file) > 1:
            return (
                None,
                RelationshipResolutionStatus.AMBIGUOUS.value,
                RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                {"candidate_count": len(same_file)},
            )

        # 3. Explicitly imported callable or Python class instantiation `Foo(...)`
        imported_calls = [
            c
            for c in resolved_imports_by_file.get(fpath, {}).get(target_name, [])
            if c.entity_type in (_CALLABLE_KINDS | _TYPE_KINDS)
        ]
        if len(imported_calls) == 1:
            return (
                imported_calls[0],
                RelationshipResolutionStatus.RESOLVED.value,
                RelationshipProvenance.STATICALLY_RESOLVED.value,
                {},
            )
        if len(imported_calls) > 1:
            return (
                None,
                RelationshipResolutionStatus.AMBIGUOUS.value,
                RelationshipProvenance.HEURISTICALLY_INFERRED.value,
                {"candidate_count": len(imported_calls)},
            )

        same_file_types = [c for c in types_by_short.get(target_name, []) if c.path == fpath]
        if len(same_file_types) == 1:
            return (
                same_file_types[0],
                RelationshipResolutionStatus.RESOLVED.value,
                RelationshipProvenance.STATICALLY_RESOLVED.value,
                {},
            )

        return (
            None,
            RelationshipResolutionStatus.UNRESOLVED.value,
            RelationshipProvenance.UNRESOLVED.value,
            {},
        )

    # Second pass: resolve EXTENDS, IMPLEMENTS, CALLS, and REFERENCES
    for item, _file_entity, local_map in parsed_local_maps:
        assert item.parse_result is not None
        fpath = item.manifest_file.file_path
        for hint in item.parse_result.relationship_hints:
            if hint.relationship_type == CodeRelationshipType.IMPORTS.value:
                continue
            src_ent = local_map.get(hint.source_local_id)
            if src_ent is None:
                continue

            if hint.relationship_type in {
                CodeRelationshipType.EXTENDS.value,
                CodeRelationshipType.IMPLEMENTS.value,
                CodeRelationshipType.REFERENCES.value,
            }:
                target_ent, res_status, res_prov, meta = _resolve_type_target(
                    src_ent, fpath, hint.target_name
                )
            elif hint.relationship_type == CodeRelationshipType.CALLS.value:
                target_ent, res_status, res_prov, meta = _resolve_call_target(
                    src_ent, fpath, hint.target_name, hint.target_kind_hint
                )
            else:
                continue

            merged_meta = dict(hint.metadata_json)
            merged_meta.update(meta)
            _add_relationship(
                source_entity=src_ent,
                target_entity=target_ent,
                relationship_type=hint.relationship_type,
                target_name=hint.target_name,
                source_path=fpath,
                start_line=hint.start_line,
                end_line=hint.end_line,
                start_byte=hint.start_byte,
                end_byte=hint.end_byte,
                resolution_status=res_status,
                resolution_provenance=res_prov,
                metadata_json=merged_meta,
            )

    # Third pass: emit deduplicated file-level DEPENDS_ON edges from resolved cross-file links.
    for src_file_id, tgt_file_id, tgt_path, prov in sorted(file_depends_edges):
        src_file_ent = entity_by_id[src_file_id]
        tgt_file_ent = entity_by_id[tgt_file_id]
        _add_relationship(
            source_entity=src_file_ent,
            target_entity=tgt_file_ent,
            relationship_type=CodeRelationshipType.DEPENDS_ON.value,
            target_name=tgt_path,
            source_path=src_file_ent.path,
            start_line=None,
            end_line=None,
            start_byte=None,
            end_byte=None,
            resolution_status=RelationshipResolutionStatus.RESOLVED.value,
            resolution_provenance=prov,
        )

    return ResolvedOSKEGraph(entities=entities, relationships=relationships)
