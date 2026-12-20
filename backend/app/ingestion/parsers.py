"""Document upload validation, sanitization, and text extraction parsers."""

from __future__ import annotations

import hashlib
import logging
import ntpath
import posixpath
import re
import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath

from docx import Document as DocxDocument
from pypdf import PdfReader
from pypdf.errors import PdfReadError

logger = logging.getLogger(__name__)

DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB
DEFAULT_MAX_PDF_PAGES = 500
DEFAULT_MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MiB
DEFAULT_MAX_DOCX_ENTRIES = 2000
DEFAULT_MAX_DOCX_COMPRESSION_RATIO = 100.0
DEFAULT_PREVIEW_MAX_CHARS = 4000

SUPPORTED_DOCUMENT_MIME_BY_EXTENSION: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".mdx": "text/markdown",
    ".txt": "text/plain",
    ".rst": "text/x-rst",
}

SUPPORTED_TEXT_EXTENSIONS = frozenset({".md", ".markdown", ".mdx", ".txt", ".rst"})
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


class DocumentParseError(Exception):
    """Structured parsing or validation failure for uploaded or repository files."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ValidatedUploadPreflight:
    """Fast pre-storage upload validation result without full text extraction."""

    sanitized_filename: str
    extension: str
    mime_type: str
    language: str
    raw_file_sha256: str
    raw_file_size_bytes: int


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    """Normalized extracted content and metadata from an uploaded document."""

    sanitized_filename: str
    extension: str
    mime_type: str
    language: str
    raw_file_sha256: str
    content_hash: str
    content_text: str
    size_bytes: int
    line_count: int
    page_count: int | None


@dataclass(frozen=True, slots=True)
class ParsedRepositoryFile:
    """Normalized UTF-8 text content and hashes for a repository source file."""

    content_text: str
    content_hash: str
    size_bytes: int
    line_count: int


def compute_sha256_bytes(data: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest of raw binary bytes."""
    return hashlib.sha256(data).hexdigest()


def compute_sha256_text(text: str) -> str:
    """Return lowercase hexadecimal SHA-256 digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_text(text: str) -> str:
    """Normalize line endings and strip leading UTF-8 BOM if present."""
    cleaned = text.lstrip("\ufeff")
    return cleaned.replace("\r\n", "\n").replace("\r", "\n")


def count_lines(text: str) -> int:
    """Count logical lines in normalized text (0 for empty text)."""
    if not text:
        return 0
    return text.count("\n") + 1


def truncate_preview(
    content_text: str,
    max_chars: int = DEFAULT_PREVIEW_MAX_CHARS,
) -> tuple[str, bool]:
    """Return a bounded preview snippet and whether truncation occurred."""
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if len(content_text) <= max_chars:
        return content_text, False
    return content_text[:max_chars], True


def sanitize_filename(raw_filename: str) -> str:
    """Extract and validate a safe single-segment filename without traversal risk."""
    if not isinstance(raw_filename, str):
        raise DocumentParseError("invalid_filename", "Filename must be a string.")

    stripped = raw_filename.strip()
    if not stripped or "\x00" in stripped:
        raise DocumentParseError("invalid_filename", "Filename is empty or contains null bytes.")

    # Reject explicit traversal or directory separators before taking basename if malformed.
    if ".." in stripped.replace("\\", "/").split("/"):
        raise DocumentParseError("invalid_filename", "Filename contains path traversal segments.")

    # Normalize both POSIX and Windows separators to isolate the final segment.
    base = posixpath.basename(ntpath.basename(stripped))
    base = _CONTROL_CHARS_RE.sub("", base).strip()

    if not base or base in {".", ".."} or "/" in base or "\\" in base:
        raise DocumentParseError("invalid_filename", "Filename is invalid after sanitization.")

    if len(base) > 255:
        stem = PurePosixPath(base).stem[:200]
        suffix = PurePosixPath(base).suffix[:32]
        base = f"{stem}{suffix}"

    stem_lower = PurePosixPath(base).stem.lower()
    if stem_lower in _WINDOWS_RESERVED_NAMES:
        raise DocumentParseError("invalid_filename", "Filename uses a reserved system name.")

    return base


def _decode_strict_utf8_text(data: bytes) -> str:
    """Validate non-binary UTF-8 bytes and return normalized text."""
    if b"\x00" in data:
        raise DocumentParseError(
            "binary_content_detected",
            "Binary NUL bytes detected in text document.",
        )
    try:
        decoded = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DocumentParseError(
            "invalid_utf8_encoding",
            "Text content must be valid UTF-8.",
        ) from exc
    return normalize_text(decoded)


def _extract_pdf_text(data: bytes, *, max_pdf_pages: int) -> tuple[str, int]:
    """Validate PDF magic bytes, enforce page ceiling, and extract text."""
    if not data.startswith(b"%PDF-"):
        raise DocumentParseError(
            "invalid_magic_bytes",
            "File does not have a valid PDF header signature.",
        )

    try:
        reader = PdfReader(BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise DocumentParseError(
                "document_parse_failed",
                "Encrypted or password-protected PDFs are not supported.",
            )
        page_count = len(reader.pages)
    except DocumentParseError:
        raise
    except (PdfReadError, ValueError, RuntimeError, OSError) as exc:
        raise DocumentParseError(
            "document_parse_failed",
            "Failed to read PDF structure.",
        ) from exc

    if page_count <= 0:
        raise DocumentParseError(
            "pdf_no_extractable_text",
            "PDF contains no pages or extractable text.",
        )

    if page_count > max_pdf_pages:
        raise DocumentParseError(
            "pdf_too_many_pages",
            f"PDF exceeds the maximum supported page count ({max_pdf_pages}).",
        )

    page_texts: list[str] = []
    try:
        for page in reader.pages:
            raw_page_text = page.extract_text() or ""
            cleaned_page = normalize_text(raw_page_text).strip()
            if cleaned_page:
                page_texts.append(cleaned_page)
    except (PdfReadError, ValueError, RuntimeError, OSError) as exc:
        raise DocumentParseError(
            "document_parse_failed",
            "Failed while extracting text from PDF pages.",
        ) from exc

    combined = "\n\n".join(page_texts).strip()
    if not combined:
        raise DocumentParseError(
            "pdf_no_extractable_text",
            "PDF contains no extractable text (scanned or image-only PDFs are not supported).",
        )

    return combined, page_count


def _validate_docx_archive(
    data: bytes,
    *,
    max_uncompressed_bytes: int,
    max_entries: int = DEFAULT_MAX_DOCX_ENTRIES,
    max_compression_ratio: float = DEFAULT_MAX_DOCX_COMPRESSION_RATIO,
) -> None:
    """Inspect ZIP headers before decompression to guard against ZIP bombs and invalid files."""
    if not data.startswith(b"PK\x03\x04"):
        raise DocumentParseError(
            "invalid_magic_bytes",
            "File does not have a valid DOCX/ZIP header signature.",
        )

    try:
        with zipfile.ZipFile(BytesIO(data), mode="r") as archive:
            infos = archive.infolist()
            if len(infos) > max_entries:
                raise DocumentParseError(
                    "zip_bomb_detected",
                    "DOCX archive exceeds maximum allowed entry count.",
                )

            names = set()
            total_uncompressed = 0
            total_compressed = 0
            for info in infos:
                if info.file_size < 0 or info.compress_size < 0:
                    raise DocumentParseError(
                        "document_parse_failed",
                        "Invalid ZIP entry size metadata in DOCX.",
                    )
                if ".." in info.filename.replace("\\", "/").split("/"):
                    raise DocumentParseError(
                        "document_parse_failed",
                        "DOCX archive contains unsafe member paths.",
                    )
                names.add(info.filename)
                total_uncompressed += info.file_size
                total_compressed += max(info.compress_size, 1)

                if total_uncompressed > max_uncompressed_bytes:
                    raise DocumentParseError(
                        "zip_bomb_detected",
                        "DOCX uncompressed size exceeds safety threshold.",
                    )

            compressed_ref = max(len(data), total_compressed, 1)
            if (
                total_uncompressed > 1024 * 1024
                and (total_uncompressed / compressed_ref) > max_compression_ratio
            ):
                raise DocumentParseError(
                    "zip_bomb_detected",
                    "DOCX compression ratio exceeds safety threshold.",
                )

            if "[Content_Types].xml" not in names or not any(
                name.startswith("word/") for name in names
            ):
                raise DocumentParseError(
                    "invalid_magic_bytes",
                    "Archive is not a valid Word (.docx) document.",
                )
    except DocumentParseError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, OSError) as exc:
        raise DocumentParseError(
            "invalid_magic_bytes",
            "Malformed DOCX ZIP archive.",
        ) from exc


def _extract_docx_text(
    data: bytes,
    *,
    max_uncompressed_bytes: int,
) -> str:
    """Validate DOCX ZIP structure safely and extract paragraphs and table text."""
    _validate_docx_archive(data, max_uncompressed_bytes=max_uncompressed_bytes)

    try:
        doc = DocxDocument(BytesIO(data))
    except Exception as exc:
        raise DocumentParseError(
            "document_parse_failed",
            "Failed to parse DOCX document XML.",
        ) from exc

    blocks: list[str] = []
    for paragraph in doc.paragraphs:
        text = normalize_text(paragraph.text).strip()
        if text:
            blocks.append(text)

    for table in doc.tables:
        for row in table.rows:
            cells = [normalize_text(cell.text).strip() for cell in row.cells]
            non_empty = [cell for cell in cells if cell]
            if non_empty:
                blocks.append(" | ".join(non_empty))

    combined = "\n\n".join(blocks).strip()
    if not combined:
        raise DocumentParseError(
            "document_parse_failed",
            "DOCX document contains no extractable text.",
        )
    return combined


def validate_upload_preflight(
    filename: str,
    data: bytes,
    *,
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    max_pdf_pages: int = DEFAULT_MAX_PDF_PAGES,
    max_docx_uncompressed_bytes: int = DEFAULT_MAX_DOCX_UNCOMPRESSED_BYTES,
    precomputed_sha256: str | None = None,
) -> ValidatedUploadPreflight:
    """Validate filename, extension, upload size, magic bytes, and archive/UTF-8 structure.

    Performs fast structural validation suitable for HTTP upload handlers without
    extracting full PDF/DOCX text synchronously inside the request lifecycle.
    """
    sanitized = sanitize_filename(filename)
    extension = PurePosixPath(sanitized).suffix.lower()

    mime_type = SUPPORTED_DOCUMENT_MIME_BY_EXTENSION.get(extension)
    if mime_type is None:
        raise DocumentParseError(
            "unsupported_media_type",
            f"Unsupported document file extension: {extension or '(none)'}.",
        )

    if not data:
        raise DocumentParseError("document_parse_failed", "Uploaded file is empty.")

    if len(data) > max_upload_bytes:
        raise DocumentParseError(
            "file_too_large",
            f"Uploaded file exceeds maximum allowed size ({max_upload_bytes} bytes).",
        )

    if extension == ".pdf":
        if not data.startswith(b"%PDF-"):
            raise DocumentParseError(
                "invalid_magic_bytes",
                "File does not have a valid PDF header signature.",
            )
        try:
            reader = PdfReader(BytesIO(data), strict=False)
            if reader.is_encrypted:
                raise DocumentParseError(
                    "document_parse_failed",
                    "Encrypted or password-protected PDFs are not supported.",
                )
            page_count = len(reader.pages)
        except DocumentParseError:
            raise
        except (PdfReadError, ValueError, RuntimeError, OSError) as exc:
            raise DocumentParseError(
                "document_parse_failed",
                "Failed to read PDF structure.",
            ) from exc
        if page_count <= 0:
            raise DocumentParseError(
                "pdf_no_extractable_text",
                "PDF contains no pages or extractable text.",
            )
        if page_count > max_pdf_pages:
            raise DocumentParseError(
                "pdf_too_many_pages",
                f"PDF exceeds the maximum supported page count ({max_pdf_pages}).",
            )
        language = "pdf"
    elif extension == ".docx":
        _validate_docx_archive(data, max_uncompressed_bytes=max_docx_uncompressed_bytes)
        language = "docx"
    elif extension in SUPPORTED_TEXT_EXTENSIONS:
        decoded = _decode_strict_utf8_text(data)
        if not decoded.strip():
            raise DocumentParseError(
                "document_parse_failed",
                "Text document contains no readable content.",
            )
        language = (
            "markdown" if extension in {".md", ".markdown", ".mdx"} else extension.lstrip(".")
        )
    else:  # pragma: no cover
        raise DocumentParseError("unsupported_media_type", "Unsupported document type.")

    return ValidatedUploadPreflight(
        sanitized_filename=sanitized,
        extension=extension,
        mime_type=mime_type,
        language=language,
        raw_file_sha256=precomputed_sha256 or compute_sha256_bytes(data),
        raw_file_size_bytes=len(data),
    )


def parse_uploaded_document(
    filename: str,
    data: bytes,
    *,
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    max_pdf_pages: int = DEFAULT_MAX_PDF_PAGES,
    max_docx_uncompressed_bytes: int = DEFAULT_MAX_DOCX_UNCOMPRESSED_BYTES,
) -> ParsedDocument:
    """Validate and extract normalized UTF-8 text from an uploaded documentation file."""
    sanitized = sanitize_filename(filename)
    extension = PurePosixPath(sanitized).suffix.lower()

    mime_type = SUPPORTED_DOCUMENT_MIME_BY_EXTENSION.get(extension)
    if mime_type is None:
        raise DocumentParseError(
            "unsupported_media_type",
            f"Unsupported document file extension: {extension or '(none)'}.",
        )

    if not data:
        raise DocumentParseError("document_parse_failed", "Uploaded file is empty.")

    if len(data) > max_upload_bytes:
        raise DocumentParseError(
            "file_too_large",
            f"Uploaded file exceeds maximum allowed size ({max_upload_bytes} bytes).",
        )

    raw_file_sha256 = compute_sha256_bytes(data)
    page_count: int | None = None

    if extension == ".pdf":
        extracted_text, page_count = _extract_pdf_text(data, max_pdf_pages=max_pdf_pages)
        language = "pdf"
    elif extension == ".docx":
        extracted_text = _extract_docx_text(
            data,
            max_uncompressed_bytes=max_docx_uncompressed_bytes,
        )
        language = "docx"
    elif extension in SUPPORTED_TEXT_EXTENSIONS:
        extracted_text = _decode_strict_utf8_text(data)
        if not extracted_text.strip():
            raise DocumentParseError(
                "document_parse_failed",
                "Text document contains no readable content.",
            )
        language = (
            "markdown" if extension in {".md", ".markdown", ".mdx"} else extension.lstrip(".")
        )
    else:  # pragma: no cover - defensive guard aligned with allowlist
        raise DocumentParseError("unsupported_media_type", "Unsupported document type.")

    content_hash = compute_sha256_text(extracted_text)
    normalized_bytes = len(extracted_text.encode("utf-8"))
    lines = count_lines(extracted_text)

    logger.debug(
        "Parsed uploaded document extension=%s bytes=%d lines=%d pages=%s",
        extension,
        len(data),
        lines,
        page_count,
    )

    return ParsedDocument(
        sanitized_filename=sanitized,
        extension=extension,
        mime_type=mime_type,
        language=language,
        raw_file_sha256=raw_file_sha256,
        content_hash=content_hash,
        content_text=extracted_text,
        size_bytes=normalized_bytes,
        line_count=lines,
        page_count=page_count,
    )


def parse_repository_text_bytes(file_path: str, raw_bytes: bytes) -> ParsedRepositoryFile:
    """Validate and normalize raw GitHub blob bytes as UTF-8 repository source text."""
    try:
        content_text = _decode_strict_utf8_text(raw_bytes)
    except DocumentParseError as exc:
        logger.debug("Skipped repository file path=%s code=%s", file_path, exc.code)
        raise

    return ParsedRepositoryFile(
        content_text=content_text,
        content_hash=compute_sha256_text(content_text),
        size_bytes=len(content_text.encode("utf-8")),
        line_count=count_lines(content_text),
    )
