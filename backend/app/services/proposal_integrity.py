"""Deterministic canonical serialization, SHA-256 integrity, and proposal safety checks."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from app.core.config import Settings
from app.ingestion.filters import (
    ALLOWED_EXACT_FILENAMES,
    ALLOWED_EXTENSIONS,
    BINARY_AND_ARTIFACT_EXTENSIONS,
    EXCLUDED_GENERATED_FILENAMES,
    is_security_excluded_path,
)
from app.ingestion.secrets import scan_content_for_secrets
from app.models.approval import ProposalActionType
from app.schemas.approval import (
    EvidenceReferenceSnapshot,
    ProposedFileOperation,
    PullRequestProposalSpec,
)

if TYPE_CHECKING:
    from app.models.approval import ActionProposal

PAYLOAD_SCHEMA_VERSION = "1.0"

_HEX_SHA_RE = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")
_BRANCH_FORBIDDEN_RE = re.compile(r"[\x00-\x1f\x7f ~^:?*\[\\]")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_PROHIBITED_CONFIG_PREFIXES: tuple[str, ...] = (
    ".github/workflows/",
    ".github/actions/",
    ".git/",
)


class ProposalValidationError(ValueError):
    """Raised when paths, operations, sizes, or secrets violate proposal safety policy."""


class PayloadIntegrityError(ValueError):
    """Raised when canonical serialization or SHA-256 integrity verification fails."""


def normalize_text_nfc(value: str) -> str:
    """Normalize line endings to LF and Unicode text to NFC."""
    lf_normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", lf_normalized)


def normalize_optional_text_nfc(value: str | None) -> str | None:
    """Normalize optional string cleanly while preserving explicit None."""
    if value is None:
        return None
    return normalize_text_nfc(value)


def normalize_git_commit_sha(raw_sha: str) -> str:
    """Validate and normalize a Git commit SHA to lowercase hex."""
    cleaned = raw_sha.strip().lower()
    if not _COMMIT_SHA_RE.fullmatch(cleaned):
        raise ProposalValidationError(
            "base_commit_sha must be a lowercase 7-to-64-character hexadecimal Git SHA."
        )
    return cleaned


def normalize_git_blob_sha(raw_sha: str | None) -> str | None:
    """Validate and normalize a Git blob SHA (40-hex SHA-1 or 64-hex SHA-256)."""
    if raw_sha is None:
        return None
    cleaned = raw_sha.strip().lower()
    if not _HEX_SHA_RE.fullmatch(cleaned):
        raise ProposalValidationError(
            "expected_blob_sha must be a valid 40- or 64-character hexadecimal Git object SHA."
        )
    return cleaned


def validate_branch_name(branch: str, *, field_name: str = "target_branch") -> str:
    """Validate a safe Git branch name without ref-injection sequences."""
    cleaned = normalize_text_nfc(branch.strip())
    if not cleaned or len(cleaned) > 255:
        raise ProposalValidationError(f"{field_name} must be between 1 and 255 characters.")
    if (
        cleaned.startswith(("-", "/", "."))
        or cleaned.endswith(("/", ".", ".lock"))
        or ".." in cleaned
        or "//" in cleaned
        or "@{" in cleaned
        or _BRANCH_FORBIDDEN_RE.search(cleaned)
    ):
        raise ProposalValidationError(f"{field_name} is not a valid Git branch name.")
    return cleaned


def validate_repo_relative_path(raw_path: str) -> str:
    """Strictly validate a repository-relative POSIX path against traversal & restricted files."""
    if not isinstance(raw_path, str):
        raise ProposalValidationError("File path must be a string.")
    if "\x00" in raw_path or any(ord(ch) < 32 for ch in raw_path):
        raise ProposalValidationError("File path contains forbidden control characters.")
    if "\\" in raw_path:
        raise ProposalValidationError("Backslash path separators are prohibited.")

    normalized = unicodedata.normalize("NFC", raw_path.strip())
    if not normalized or len(normalized) > 512:
        raise ProposalValidationError("File path must be between 1 and 512 characters.")
    if normalized.startswith("/") or normalized.endswith("/") or "//" in normalized:
        raise ProposalValidationError(
            "File path must be repository-relative without leading/trailing slashes."
        )
    if _WINDOWS_DRIVE_RE.match(normalized):
        raise ProposalValidationError("Absolute or drive-prefixed file paths are prohibited.")

    posix = PurePosixPath(normalized)
    parts = posix.parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ProposalValidationError("Path traversal segments ('.' or '..') are prohibited.")

    lowered_path = normalized.lower()
    if any(lowered_path.startswith(prefix) for prefix in _PROHIBITED_CONFIG_PREFIXES):
        raise ProposalValidationError(
            f"Modifications targeting protected repository path '{normalized}' are prohibited."
        )

    security_reason = is_security_excluded_path(normalized)
    if security_reason is not None:
        raise ProposalValidationError(
            f"Path '{normalized}' is prohibited by repository security policy ({security_reason})."
        )

    filename_lower = posix.name.lower()
    if filename_lower in EXCLUDED_GENERATED_FILENAMES:
        raise ProposalValidationError(
            f"Modifications to generated lockfile '{normalized}' are prohibited."
        )

    suffix_lower = posix.suffix.lower()
    if suffix_lower in BINARY_AND_ARTIFACT_EXTENSIONS:
        raise ProposalValidationError(
            f"Binary or artifact file type '{suffix_lower}' is not allowed in proposals."
        )

    if filename_lower not in ALLOWED_EXACT_FILENAMES and suffix_lower not in ALLOWED_EXTENSIONS:
        raise ProposalValidationError(
            f"Unsupported or prohibited file type for path '{normalized}'."
        )

    return normalized


def _validate_no_floats(value: Any, *, path: str = "$") -> None:
    if isinstance(value, float):
        raise PayloadIntegrityError(
            f"Canonical payload cannot contain floating-point number at {path}."
        )
    if isinstance(value, dict):
        for k, v in value.items():
            _validate_no_floats(v, path=f"{path}.{k}")
    elif isinstance(value, list | tuple):
        for idx, item in enumerate(value):
            _validate_no_floats(item, path=f"{path}[{idx}]")


def validate_and_normalize_proposal_payload(
    *,
    action_type: ProposalActionType,
    title: str,
    description: str,
    target_branch: str,
    base_commit_sha: str,
    file_operations: list[ProposedFileOperation],
    pull_request: PullRequestProposalSpec | None,
    settings: Settings,
) -> tuple[str, str, str, str, list[ProposedFileOperation], PullRequestProposalSpec | None]:
    """Validate path safety, duplicate conflicts, secrets, and size limits cleanly."""
    norm_title = normalize_text_nfc(title.strip())
    norm_desc = normalize_text_nfc(description.strip())
    if not norm_title or len(norm_title) > 200:
        raise ProposalValidationError("Proposal title must be 1 to 200 characters.")
    if not norm_desc or len(norm_desc) > settings.approval_max_description_chars:
        raise ProposalValidationError(
            f"Proposal description exceeds maximum length of "
            f"{settings.approval_max_description_chars} characters."
        )

    norm_branch = validate_branch_name(target_branch, field_name="target_branch")
    norm_commit = normalize_git_commit_sha(base_commit_sha)

    if not file_operations:
        raise ProposalValidationError("At least one file operation is required.")
    if len(file_operations) > settings.approval_max_files_per_proposal:
        raise ProposalValidationError(
            f"Proposal exceeds maximum file limit of {settings.approval_max_files_per_proposal}."
        )

    if action_type == ProposalActionType.CREATE_PULL_REQUEST:
        if pull_request is None:
            raise ProposalValidationError(
                "CREATE_PULL_REQUEST proposals require structured pull_request metadata."
            )
        norm_pr_title = normalize_text_nfc(pull_request.title.strip())
        norm_pr_body = normalize_text_nfc(pull_request.body.strip())
        norm_head = validate_branch_name(
            pull_request.head_branch, field_name="pull_request.head_branch"
        )
        norm_base = validate_branch_name(
            pull_request.base_branch, field_name="pull_request.base_branch"
        )
        if norm_head == norm_base:
            raise ProposalValidationError("pull_request.head_branch and base_branch must differ.")
        if norm_base != norm_branch:
            raise ProposalValidationError(
                "pull_request.base_branch must match the proposal target_branch."
            )
        for label, text_val in (
            ("pull_request.title", norm_pr_title),
            ("pull_request.body", norm_pr_body),
        ):
            scan = scan_content_for_secrets(text_val)
            if scan.detected:
                raise ProposalValidationError(
                    f"Secret detected in {label} ({scan.rule_id} at line {scan.line_number})."
                )
        norm_pr: PullRequestProposalSpec | None = PullRequestProposalSpec(
            title=norm_pr_title,
            body=norm_pr_body,
            head_branch=norm_head,
            base_branch=norm_base,
            draft=bool(pull_request.draft),
        )
    else:
        if pull_request is not None:
            raise ProposalValidationError(
                "pull_request metadata is only permitted for "
                f"{ProposalActionType.CREATE_PULL_REQUEST.value}."
            )
        norm_pr = None

    for label, text_val in (("title", norm_title), ("description", norm_desc)):
        scan = scan_content_for_secrets(text_val)
        if scan.detected:
            raise ProposalValidationError(
                f"Secret detected in proposal {label} ({scan.rule_id} at line {scan.line_number})."
            )

    seen_paths: set[str] = set()
    normalized_ops: list[ProposedFileOperation] = []
    total_bytes = 0

    for op in file_operations:
        if (
            action_type != ProposalActionType.CREATE_PULL_REQUEST
            and op.operation_type != action_type.value
        ):
            raise ProposalValidationError(
                f"Operation type '{op.operation_type}' is incompatible with "
                f"proposal action_type '{action_type.value}'."
            )

        norm_path = validate_repo_relative_path(op.path)
        if norm_path in seen_paths:
            raise ProposalValidationError(
                f"Conflicting duplicate file operation targeting path '{norm_path}'."
            )
        seen_paths.add(norm_path)

        norm_blob_sha = normalize_git_blob_sha(op.expected_blob_sha)
        norm_content = normalize_optional_text_nfc(op.proposed_content)
        norm_diff = normalize_optional_text_nfc(op.unified_diff)

        if norm_content is not None:
            content_bytes = len(norm_content.encode("utf-8"))
            if content_bytes > settings.approval_max_file_bytes:
                raise ProposalValidationError(
                    f"Proposed content for '{norm_path}' exceeds maximum file size "
                    f"({settings.approval_max_file_bytes} bytes)."
                )
            total_bytes += content_bytes
            scan = scan_content_for_secrets(norm_content)
            if scan.detected:
                raise ProposalValidationError(
                    f"Potential secret detected in '{norm_path}' "
                    f"({scan.rule_id} at line {scan.line_number})."
                )

        if norm_diff is not None:
            diff_bytes = len(norm_diff.encode("utf-8"))
            if diff_bytes > settings.approval_max_diff_bytes:
                raise ProposalValidationError(
                    f"Unified diff for '{norm_path}' exceeds maximum diff size "
                    f"({settings.approval_max_diff_bytes} bytes)."
                )
            total_bytes += diff_bytes
            scan = scan_content_for_secrets(norm_diff)
            if scan.detected:
                raise ProposalValidationError(
                    f"Potential secret detected in diff for '{norm_path}' "
                    f"({scan.rule_id} at line {scan.line_number})."
                )

        if total_bytes > settings.approval_max_total_bytes:
            raise ProposalValidationError(
                "Total proposal payload size exceeds maximum "
                f"({settings.approval_max_total_bytes} bytes)."
            )

        normalized_ops.append(
            ProposedFileOperation(
                path=norm_path,
                operation_type=op.operation_type,
                expected_blob_sha=norm_blob_sha,
                proposed_content=norm_content,
                unified_diff=norm_diff,
                encoding="utf-8",
                source_metadata=op.source_metadata,
            )
        )

    normalized_ops.sort(key=lambda item: item.path)
    return norm_title, norm_desc, norm_branch, norm_commit, normalized_ops, norm_pr


def build_canonical_payload_dict(
    *,
    payload_schema_version: str,
    organization_id: uuid.UUID,
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    action_type: ProposalActionType,
    target_branch: str,
    base_commit_sha: str,
    source_snapshot_id: uuid.UUID | None,
    source_investigation_id: uuid.UUID | None,
    finding_ids: list[uuid.UUID],
    evidence_references: list[EvidenceReferenceSnapshot],
    file_operations: list[ProposedFileOperation],
    pull_request: PullRequestProposalSpec | None,
) -> dict[str, Any]:
    """Construct the deterministic execution-relevant dictionary with explicit nulls."""
    sorted_findings = sorted({str(fid) for fid in finding_ids})
    sorted_evidence = sorted(
        evidence_references,
        key=lambda ev: (str(ev.evidence_id), ev.evidence_ref),
    )
    sorted_ops = sorted(file_operations, key=lambda op: op.path)

    canonical_ops = []
    for op in sorted_ops:
        norm_content = normalize_optional_text_nfc(op.proposed_content)
        norm_diff = normalize_optional_text_nfc(op.unified_diff)
        content_sha256 = (
            hashlib.sha256(norm_content.encode("utf-8")).hexdigest()
            if norm_content is not None
            else None
        )
        canonical_ops.append(
            {
                "content_sha256": content_sha256,
                "encoding": op.encoding,
                "expected_blob_sha": normalize_git_blob_sha(op.expected_blob_sha),
                "operation_type": op.operation_type,
                "path": op.path,
                "proposed_content": norm_content,
                "source_metadata": {
                    "evidence_refs": sorted(
                        {
                            ref.strip().upper()
                            for ref in op.source_metadata.evidence_refs
                            if ref.strip()
                        }
                    ),
                    "finding_ref": (
                        str(op.source_metadata.finding_ref)
                        if op.source_metadata.finding_ref is not None
                        else None
                    ),
                    "language": normalize_optional_text_nfc(op.source_metadata.language),
                    "summary": normalize_optional_text_nfc(op.source_metadata.summary),
                },
                "unified_diff": norm_diff,
            }
        )

    canonical_evidence = [
        {
            "commit_sha": ev.commit_sha,
            "document_id": str(ev.document_id),
            "document_version_id": str(ev.document_version_id),
            "end_line": ev.end_line,
            "evidence_id": str(ev.evidence_id),
            "evidence_ref": ev.evidence_ref,
            "file_path": ev.file_path,
            "git_blob_sha": ev.git_blob_sha,
            "repository_id": str(ev.repository_id) if ev.repository_id is not None else None,
            "repository_snapshot_id": (
                str(ev.repository_snapshot_id) if ev.repository_snapshot_id is not None else None
            ),
            "start_line": ev.start_line,
        }
        for ev in sorted_evidence
    ]

    canonical_pr = {
        "base_branch": normalize_text_nfc(pull_request.base_branch) if pull_request else None,
        "body": normalize_text_nfc(pull_request.body) if pull_request else None,
        "draft": bool(pull_request.draft) if pull_request else None,
        "head_branch": normalize_text_nfc(pull_request.head_branch) if pull_request else None,
        "title": normalize_text_nfc(pull_request.title) if pull_request else None,
    }

    canonical_obj: dict[str, Any] = {
        "action_type": action_type.value,
        "base_commit_sha": normalize_git_commit_sha(base_commit_sha),
        "evidence_references": canonical_evidence,
        "file_operations": canonical_ops,
        "finding_ids": sorted_findings,
        "organization_id": str(organization_id),
        "payload_schema_version": payload_schema_version,
        "project_id": str(project_id),
        "pull_request": canonical_pr,
        "repository_id": str(repository_id),
        "source_investigation_id": (
            str(source_investigation_id) if source_investigation_id is not None else None
        ),
        "source_snapshot_id": (str(source_snapshot_id) if source_snapshot_id is not None else None),
        "target_branch": validate_branch_name(target_branch),
    }
    _validate_no_floats(canonical_obj)
    return canonical_obj


def serialize_canonical_payload(canonical_obj: dict[str, Any]) -> bytes:
    """Serialize canonical dictionary deterministically to UTF-8 JSON bytes."""
    _validate_no_floats(canonical_obj)
    serialized = json.dumps(
        canonical_obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return serialized.encode("utf-8")


def compute_canonical_payload_and_hash(
    *,
    payload_schema_version: str = PAYLOAD_SCHEMA_VERSION,
    organization_id: uuid.UUID,
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    action_type: ProposalActionType,
    target_branch: str,
    base_commit_sha: str,
    source_snapshot_id: uuid.UUID | None,
    source_investigation_id: uuid.UUID | None,
    finding_ids: list[uuid.UUID],
    evidence_references: list[EvidenceReferenceSnapshot],
    file_operations: list[ProposedFileOperation],
    pull_request: PullRequestProposalSpec | None,
) -> tuple[dict[str, Any], str, str]:
    """Return (stored_payload_json, canonical_utf8_text, payload_sha256)."""
    if payload_schema_version != PAYLOAD_SCHEMA_VERSION:
        raise PayloadIntegrityError(
            f"Unsupported payload schema version {payload_schema_version!r}."
        )
    canonical_dict = build_canonical_payload_dict(
        payload_schema_version=payload_schema_version,
        organization_id=organization_id,
        project_id=project_id,
        repository_id=repository_id,
        action_type=action_type,
        target_branch=target_branch,
        base_commit_sha=base_commit_sha,
        source_snapshot_id=source_snapshot_id,
        source_investigation_id=source_investigation_id,
        finding_ids=finding_ids,
        evidence_references=evidence_references,
        file_operations=file_operations,
        pull_request=pull_request,
    )
    canonical_bytes = serialize_canonical_payload(canonical_dict)
    canonical_text = canonical_bytes.decode("utf-8")
    digest = hashlib.sha256(canonical_bytes).hexdigest()

    stored_payload = {
        "file_operations": [
            op.model_dump(mode="json") for op in sorted(file_operations, key=lambda o: o.path)
        ],
        "pull_request": pull_request.model_dump(mode="json") if pull_request is not None else None,
        "finding_ids": sorted({str(fid) for fid in finding_ids}),
        "evidence_references": canonical_dict["evidence_references"],
    }
    return stored_payload, canonical_text, digest


@dataclass(frozen=True, slots=True)
class PayloadVerificationResult:
    """Outcome of reconstructing and verifying a persisted ActionProposal's cryptographic hash."""

    valid: bool
    computed_sha256: str | None
    reason: str | None = None


def verify_proposal_payload_integrity(proposal: ActionProposal) -> PayloadVerificationResult:
    """Reconstruct canonical payload bytes from ORM columns and verify SHA-256 + snapshot."""
    try:
        if proposal.payload_schema_version != PAYLOAD_SCHEMA_VERSION:
            return PayloadVerificationResult(
                valid=False,
                computed_sha256=None,
                reason=f"Unsupported payload schema version {proposal.payload_schema_version!r}.",
            )
        raw_payload = proposal.payload_json
        if not isinstance(raw_payload, dict):
            return PayloadVerificationResult(
                valid=False,
                computed_sha256=None,
                reason="Stored payload_json must be an object.",
            )

        _validate_no_floats(raw_payload, path="stored.payload_json")

        raw_ops = raw_payload.get("file_operations")
        if not isinstance(raw_ops, list) or not raw_ops:
            return PayloadVerificationResult(
                valid=False,
                computed_sha256=None,
                reason="Stored payload_json is missing file_operations.",
            )
        parsed_ops = [ProposedFileOperation.model_validate(item) for item in raw_ops]

        raw_pr = raw_payload.get("pull_request")
        parsed_pr = PullRequestProposalSpec.model_validate(raw_pr) if raw_pr is not None else None

        raw_findings = raw_payload.get("finding_ids") or []
        parsed_findings = [uuid.UUID(str(item)) for item in raw_findings]

        raw_evidence = raw_payload.get("evidence_references") or []
        parsed_evidence = [EvidenceReferenceSnapshot.model_validate(item) for item in raw_evidence]

        _, reconstructed_text, reconstructed_sha256 = compute_canonical_payload_and_hash(
            payload_schema_version=proposal.payload_schema_version,
            organization_id=proposal.organization_id,
            project_id=proposal.project_id,
            repository_id=proposal.repository_id,
            action_type=ProposalActionType(proposal.action_type),
            target_branch=proposal.target_branch,
            base_commit_sha=proposal.base_commit_sha,
            source_snapshot_id=proposal.source_snapshot_id,
            source_investigation_id=proposal.source_investigation_id,
            finding_ids=parsed_findings,
            evidence_references=parsed_evidence,
            file_operations=parsed_ops,
            pull_request=parsed_pr,
        )

        if reconstructed_sha256 != proposal.payload_sha256:
            return PayloadVerificationResult(
                valid=False,
                computed_sha256=reconstructed_sha256,
                reason="Payload SHA-256 mismatch detected against persisted proposal attributes.",
            )

        if proposal.canonical_payload_snapshot is not None:
            snapshot_bytes = proposal.canonical_payload_snapshot.encode("utf-8")
            snapshot_hash = hashlib.sha256(snapshot_bytes).hexdigest()
            if (
                proposal.canonical_payload_snapshot != reconstructed_text
                or snapshot_hash != proposal.payload_sha256
            ):
                return PayloadVerificationResult(
                    valid=False,
                    computed_sha256=reconstructed_sha256,
                    reason=(
                        "Submitted canonical_payload_snapshot diverged from reconstructed payload."
                    ),
                )

        if (
            proposal.approved_payload_sha256 is not None
            and proposal.approved_payload_sha256 != proposal.payload_sha256
        ):
            return PayloadVerificationResult(
                valid=False,
                computed_sha256=reconstructed_sha256,
                reason="Approved payload SHA-256 does not match proposal payload_sha256.",
            )

        return PayloadVerificationResult(valid=True, computed_sha256=reconstructed_sha256)
    except Exception as exc:
        return PayloadVerificationResult(
            valid=False,
            computed_sha256=None,
            reason=f"Payload integrity verification failed: {exc}",
        )
