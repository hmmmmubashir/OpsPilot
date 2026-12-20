"""Repository file filtering, language classification, secret scanning, and doc parsers."""

from app.ingestion.filters import (
    FileFilterDecision,
    RepoFilterBatchResult,
    RepositoryFileFilter,
    RepoTreeEntry,
    compile_gitignore_spec,
    is_security_excluded_path,
)
from app.ingestion.languages import detect_language
from app.ingestion.parsers import (
    DEFAULT_MAX_DOCX_UNCOMPRESSED_BYTES,
    DEFAULT_MAX_PDF_PAGES,
    DEFAULT_MAX_UPLOAD_BYTES,
    DEFAULT_PREVIEW_MAX_CHARS,
    SUPPORTED_DOCUMENT_MIME_BY_EXTENSION,
    DocumentParseError,
    ParsedDocument,
    ParsedRepositoryFile,
    compute_sha256_bytes,
    compute_sha256_text,
    count_lines,
    normalize_text,
    parse_repository_text_bytes,
    parse_uploaded_document,
    sanitize_filename,
    truncate_preview,
)
from app.ingestion.secrets import SecretScanResult, scan_content_for_secrets

__all__ = [
    "DEFAULT_MAX_DOCX_UNCOMPRESSED_BYTES",
    "DEFAULT_MAX_PDF_PAGES",
    "DEFAULT_MAX_UPLOAD_BYTES",
    "DEFAULT_PREVIEW_MAX_CHARS",
    "DocumentParseError",
    "FileFilterDecision",
    "ParsedDocument",
    "ParsedRepositoryFile",
    "RepoFilterBatchResult",
    "RepoTreeEntry",
    "RepositoryFileFilter",
    "SUPPORTED_DOCUMENT_MIME_BY_EXTENSION",
    "SecretScanResult",
    "compile_gitignore_spec",
    "compute_sha256_bytes",
    "compute_sha256_text",
    "count_lines",
    "detect_language",
    "is_security_excluded_path",
    "normalize_text",
    "parse_repository_text_bytes",
    "parse_uploaded_document",
    "sanitize_filename",
    "scan_content_for_secrets",
    "truncate_preview",
]
