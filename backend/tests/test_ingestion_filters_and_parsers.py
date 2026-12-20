"""Tests for repository file filtering, secret scanning, and document parsers."""

import zipfile
from io import BytesIO

import pytest
from docx import Document as DocxDocument
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.ingestion import (
    DocumentParseError,
    RepositoryFileFilter,
    RepoTreeEntry,
    compute_sha256_bytes,
    compute_sha256_text,
    detect_language,
    is_security_excluded_path,
    parse_repository_text_bytes,
    parse_uploaded_document,
    sanitize_filename,
    scan_content_for_secrets,
    truncate_preview,
)


def _build_pdf_with_text(text: str, *, page_count: int = 1) -> bytes:
    """Construct a minimal real PDF containing extractable text using pypdf."""
    writer = PdfWriter()
    for _ in range(page_count):
        page = writer.add_blank_page(width=612, height=792)
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font_dict)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        stream = DecodedStreamObject()
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream.set_data(f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1"))
        stream_ref = writer._add_object(stream)
        page[NameObject("/Contents")] = stream_ref

    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_blank_pdf(page_count: int = 1) -> bytes:
    """Construct a valid PDF with blank/image-only pages containing zero extractable text."""
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=612, height=792)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_docx_bytes(paragraphs: list[str], table_rows: list[list[str]] | None = None) -> bytes:
    """Construct a valid .docx binary in memory using python-docx."""
    doc = DocxDocument()
    for para in paragraphs:
        doc.add_paragraph(para)
    if table_rows:
        table = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r_idx, row in enumerate(table_rows):
            for c_idx, cell_val in enumerate(row):
                table.cell(r_idx, c_idx).text = cell_val
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_security_exclusions_override_gitignore_negations() -> None:
    file_filter = RepositoryFileFilter(
        gitignore_lines=[
            "*.log",
            "!.env",
            "!secrets.json",
            "!node_modules/safe-pkg/index.js",
            "!important.md",
        ]
    )

    entries = [
        RepoTreeEntry(path=".env", blob_sha="a1", size_bytes=128),
        RepoTreeEntry(path="config/.env.production", blob_sha="a2", size_bytes=256),
        RepoTreeEntry(path=".env.example", blob_sha="a3", size_bytes=256),
        RepoTreeEntry(path="certs/server.pem", blob_sha="a4", size_bytes=512),
        RepoTreeEntry(path="keys/id_ed25519", blob_sha="a5", size_bytes=512),
        RepoTreeEntry(path="secrets.json", blob_sha="a6", size_bytes=200),
        RepoTreeEntry(path="node_modules/safe-pkg/index.js", blob_sha="a7", size_bytes=200),
        RepoTreeEntry(path=".venv/lib/site.py", blob_sha="a8", size_bytes=200),
        RepoTreeEntry(path=".git/config", blob_sha="a9", size_bytes=200),
        RepoTreeEntry(path="app/debug.log", blob_sha="b1", size_bytes=100),
        RepoTreeEntry(path="important.md", blob_sha="b2", size_bytes=400),
        RepoTreeEntry(path="backend/app/main.py", blob_sha="b3", size_bytes=1200),
        RepoTreeEntry(path="Dockerfile", blob_sha="b4", size_bytes=300),
        RepoTreeEntry(path="frontend/dist/app.min.js", blob_sha="b5", size_bytes=5000),
    ]

    result = file_filter.filter_entries(entries)
    accepted_paths = {e.path for e in result.accepted}
    skipped_map = {e.path: reason for e, reason in result.skipped}

    assert accepted_paths == {".env.example", "important.md", "backend/app/main.py", "Dockerfile"}
    assert skipped_map[".env"] == "secret_filename_excluded"
    assert skipped_map["config/.env.production"] == "secret_filename_excluded"
    assert skipped_map["certs/server.pem"] == "secret_filename_excluded"
    assert skipped_map["keys/id_ed25519"] == "secret_filename_excluded"
    assert skipped_map["secrets.json"] == "secret_filename_excluded"
    assert skipped_map["node_modules/safe-pkg/index.js"] == "excluded_directory:node_modules"
    assert skipped_map[".venv/lib/site.py"] == "excluded_directory:.venv"
    assert skipped_map[".git/config"] == "excluded_directory:.git"
    assert skipped_map["frontend/dist/app.min.js"] == "excluded_directory:dist"
    assert skipped_map["app/debug.log"] == "ignored_by_gitignore"


def test_repository_filter_enforces_file_and_repo_limits() -> None:
    file_filter = RepositoryFileFilter(
        max_file_bytes=500,
        max_files=2,
        max_total_bytes=700,
    )
    entries = [
        RepoTreeEntry(path="a.py", blob_sha="s1", size_bytes=400),
        RepoTreeEntry(path="b.py", blob_sha="s2", size_bytes=400),  # hits total_bytes 700
        RepoTreeEntry(path="c.py", blob_sha="s3", size_bytes=200),  # fits under 700
        RepoTreeEntry(path="d.py", blob_sha="s4", size_bytes=50),   # hits max_files=2
        RepoTreeEntry(path="big.py", blob_sha="s5", size_bytes=501),  # exceeds max_file_bytes
        RepoTreeEntry(path="logo.png", blob_sha="s6", size_bytes=100),  # binary extension
        RepoTreeEntry(path="notes.unknownext", blob_sha="s7", size_bytes=50),  # unsupported ext
    ]

    result = file_filter.filter_entries(entries)
    accepted_paths = [e.path for e in result.accepted]
    skipped_map = {e.path: reason for e, reason in result.skipped}

    assert accepted_paths == ["a.py", "c.py"]
    assert result.total_accepted_bytes == 600
    assert skipped_map["b.py"] == "repo_max_total_bytes_limit_reached"
    assert skipped_map["d.py"] == "repo_max_files_limit_reached"
    assert skipped_map["big.py"] == "file_exceeds_max_size"
    assert skipped_map["logo.png"] == "excluded_binary_or_artifact"
    assert skipped_map["notes.unknownext"] == "unsupported_extension"
    assert is_security_excluded_path("../escape.py") == "unsafe_path"
    assert detect_language("backend/app/main.py") == "python"
    assert detect_language("Dockerfile") == "dockerfile"


@pytest.mark.parametrize(
    ("secret_sample", "expected_rule"),
    [
        ("-----BEGIN RSA PRIVATE KEY-----\nABC\n", "private_key_block"),
        ("TOKEN = '" + "_".join(["ghp", "1234567890abcdefghij1234567890ab"]) + "'", "github_token"),
        ("AWS_KEY = '" + "".join(["AKIA", "IOSFODNN7EXAMPLE"]) + "'", "aws_access_key_id"),
        (
            "aws_secret_access_key="
            + "".join(["wJalrXUtnFEMI/K7MDENG", "/bPxRfiCYEXAMPLEKEY"]),
            "aws_secret_access_key",
        ),
        (
            "OPENAI_API_KEY='" + "-".join(["sk", "proj", "abcdefghijklmnopqrstuvwxyz123456"]) + "'",
            "openai_api_key",
        ),
        (
            "ANTHROPIC='" + "-".join(["sk", "ant", "api03", "abcdefghijklmnopqrstuvwxyz"]) + "'",
            "anthropic_api_key",
        ),
        (
            "GOOGLE_KEY='" + "".join(["AIza", "SyDaGmWKa4JsXZ-HjGw7ISLn_3namBGewQe"]) + "'",
            "google_api_key",
        ),
        (
            "SLACK='"
            + "-".join(["xoxb", "123456789012", "123456789012", "abcdefghijklmnop"])
            + "'",
            "slack_token",
        ),
        (
            "STRIPE='"
            + "_".join(["sk", "live", "51NxYzAbCdEfGhIjKlMnOpQrStUvWx"])
            + "'",
            "stripe_live_key",
        ),
        (
            "DATABASE_URL=postgresql://opspilot:sUpErSeCrEtPass99@db.internal:5432/prod",
            "connection_string_credentials",
        ),
        ('password = "RealProdPassword!987"', "credential_assignment"),
    ],
)
def test_secret_scanner_detects_high_confidence_secrets_without_leaking_value(
    secret_sample: str,
    expected_rule: str,
) -> None:
    result = scan_content_for_secrets(secret_sample)
    assert result.detected is True
    assert result.rule_id == expected_rule
    assert result.reason == f"secret_content_detected:{expected_rule}"
    # SecretScanResult must never contain the actual raw secret material
    serialized = repr(result)
    for snippet in ("wJalrXUtnFEMI", "sUpErSeCrEtPass99", "RealProdPassword!987", "AKIAIOSFODNN7"):
        assert snippet not in serialized


def test_secret_scanner_avoids_placeholder_false_positives() -> None:
    safe_env_template = (
        "DATABASE_URL=postgresql://postgres:change_me_placeholder@localhost:5432/opspilot\n"
        'JWT_SECRET="your_example_dev_secret_here"\n'
        'API_KEY="xxxxxxxxxxxxxxxxxxxx"\n'
        "def health() -> dict[str, str]:\n"
        '    return {"status": "ok"}\n'
    )
    result = scan_content_for_secrets(safe_env_template)
    assert result.detected is False
    assert result.rule_id is None


def test_parse_uploaded_pdf_valid_empty_and_page_limit() -> None:
    pdf_bytes = _build_pdf_with_text("OpsPilot Architecture Evidence")
    parsed = parse_uploaded_document("architecture.pdf", pdf_bytes)

    assert parsed.sanitized_filename == "architecture.pdf"
    assert parsed.mime_type == "application/pdf"
    assert parsed.page_count == 1
    assert "OpsPilot Architecture Evidence" in parsed.content_text
    assert parsed.raw_file_sha256 == compute_sha256_bytes(pdf_bytes)
    assert parsed.content_hash == compute_sha256_text(parsed.content_text)
    assert parsed.raw_file_sha256 != parsed.content_hash

    blank_pdf = _build_blank_pdf(page_count=2)
    with pytest.raises(DocumentParseError) as exc_info:
        parse_uploaded_document("scanned.pdf", blank_pdf)
    assert exc_info.value.code == "pdf_no_extractable_text"

    three_page_pdf = _build_pdf_with_text("Page text", page_count=3)
    with pytest.raises(DocumentParseError) as limit_exc:
        parse_uploaded_document("large.pdf", three_page_pdf, max_pdf_pages=2)
    assert limit_exc.value.code == "pdf_too_many_pages"


def test_parse_uploaded_docx_and_zip_bomb_protection() -> None:
    docx_bytes = _build_docx_bytes(
        ["Runbook Section 1", "Restart Celery workers safely."],
        table_rows=[["Service", "Port"], ["Postgres", "5432"]],
    )
    parsed = parse_uploaded_document("runbook.docx", docx_bytes)
    assert parsed.sanitized_filename == "runbook.docx"
    assert "Runbook Section 1" in parsed.content_text
    assert "Postgres | 5432" in parsed.content_text

    # Build a compressed ZIP disguised as .docx whose uncompressed size triggers zip_bomb_detected
    bomb_buf = BytesIO()
    with zipfile.ZipFile(bomb_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "A" * 50000)

    with pytest.raises(DocumentParseError) as exc_info:
        parse_uploaded_document(
            "bomb.docx",
            bomb_buf.getvalue(),
            max_docx_uncompressed_bytes=4096,
        )
    assert exc_info.value.code == "zip_bomb_detected"


def test_parse_uploaded_markdown_txt_rst_and_rejects_bad_magic_and_encoding() -> None:
    md_bytes = "\ufeff# OpsPilot\r\nLine one\rLine two".encode("utf-8")
    parsed_md = parse_uploaded_document("README.md", md_bytes)
    assert parsed_md.language == "markdown"
    assert parsed_md.content_text == "# OpsPilot\nLine one\nLine two"
    assert parsed_md.line_count == 3

    rst_bytes = b"OpsPilot Guide\n==============\n\nDetails here."
    parsed_rst = parse_uploaded_document("guide.rst", rst_bytes)
    assert parsed_rst.language == "rst"
    assert parsed_rst.mime_type == "text/x-rst"

    # Windows PE .exe bytes renamed to .pdf must fail magic-byte verification
    with pytest.raises(DocumentParseError) as bad_pdf:
        parse_uploaded_document("malware.pdf", b"MZ\x90\x00fake-executable")
    assert bad_pdf.value.code == "invalid_magic_bytes"

    # Non-Word ZIP renamed to .docx fails internal Word archive structure check
    fake_zip = BytesIO()
    with zipfile.ZipFile(fake_zip, mode="w") as zf:
        zf.writestr("hello.txt", "not a docx")
    with pytest.raises(DocumentParseError) as bad_docx:
        parse_uploaded_document("fake.docx", fake_zip.getvalue())
    assert bad_docx.value.code == "invalid_magic_bytes"

    # Invalid UTF-8 & binary NUL bytes rejected
    with pytest.raises(DocumentParseError) as bad_utf8:
        parse_uploaded_document("notes.txt", b"\xff\xfe\x00\x00")
    assert bad_utf8.value.code in {"binary_content_detected", "invalid_utf8_encoding"}

    with pytest.raises(DocumentParseError) as bad_repo_utf8:
        parse_repository_text_bytes("src/app.py", b"\x80\x81bad-utf8")
    assert bad_repo_utf8.value.code == "invalid_utf8_encoding"


def test_filename_sanitization_and_preview_truncation() -> None:
    assert sanitize_filename(r"C:\Users\Alice\docs\runbook.md") == "runbook.md"

    for bad_name in ["../secret.txt", "dir/../../etc/passwd", "CON.txt", "bad\x00.md", ""]:
        with pytest.raises(DocumentParseError) as exc_info:
            sanitize_filename(bad_name)
        assert exc_info.value.code == "invalid_filename"

    long_text = "x" * 4500
    preview, truncated = truncate_preview(long_text, max_chars=4000)
    assert len(preview) == 4000
    assert truncated is True

    short_preview, short_truncated = truncate_preview("hello", max_chars=4000)
    assert short_preview == "hello"
    assert short_truncated is False
