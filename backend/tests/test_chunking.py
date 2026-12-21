"""Deterministic unit tests for Markdown, RST, PDF/DOCX, and source code chunkers."""

from __future__ import annotations

import pytest

from app.ai.rag.chunking import (
    ChunkingConfig,
    ChunkInput,
    build_default_chunker_registry,
)
from app.ai.rag.embeddings import build_document_embedding_input, estimate_token_count
from app.models.document_chunk import DocumentChunkKind


def _assert_line_bounds_match_source(source_text: str, chunks: list) -> None:
    lines = source_text.splitlines()
    for idx, chunk in enumerate(chunks):
        assert chunk.chunk_index == idx
        assert chunk.start_line >= 1
        assert chunk.end_line >= chunk.start_line
        assert chunk.end_line <= len(lines)
        assert chunk.content
        assert not chunk.content.startswith("search_document:")
        assert not chunk.content.startswith("path: ")
        # Verify canonical embedding construction stays comfortably within configured budget.
        canonical = build_document_embedding_input(
            chunk.content,
            context_prefix=chunk.context_prefix,
        )
        assert estimate_token_count(canonical.text) + 2 <= 8192


def test_markdown_chunker_preserves_headings_fences_and_exact_lines() -> None:
    md_text = "\n".join(
        [
            "# Architecture",
            "OpsPilot uses PostgreSQL and Redis.",
            "",
            "## Storage",
            "Local blob storage saves raw uploads.",
            "",
            "```python",
            "def read_blob(key: str) -> bytes:",
            "    return b'ok'",
            "```",
            "",
            "### Retention",
            "Pinned versions are preserved during cleanup.",
        ]
    )
    registry = build_default_chunker_registry()
    config = ChunkingConfig(target_tokens=60, overlap_tokens=15, max_tokens=120, min_tokens=10)
    chunks = registry.chunk_document(
        ChunkInput(
            content_text=md_text,
            source_type="repo_file",
            file_path="docs/architecture.md",
            title="architecture.md",
            language="markdown",
            commit_sha="abc123def456789",
        ),
        config,
    )

    assert len(chunks) >= 2
    _assert_line_bounds_match_source(md_text, chunks)
    assert all(c.chunk_kind == DocumentChunkKind.DOC_SECTION.value for c in chunks)
    section_paths = [c.section_path for c in chunks]
    assert "Architecture" in section_paths
    assert any(path and "Architecture > Storage" in path for path in section_paths)
    assert any("def read_blob" in c.content and "```" in c.content for c in chunks)
    assert chunks[0].context_prefix is not None
    assert "docs/architecture.md" in chunks[0].context_prefix
    assert "abc123def456" in chunks[0].context_prefix


def test_rst_chunker_tracks_underline_sections() -> None:
    rst_text = "\n".join(
        [
            "Deployment Guide",
            "================",
            "",
            "Run PostgreSQL and Redis via Docker Compose.",
            "",
            "Workers",
            "-------",
            "",
            "Start Celery using solo pool on Windows.",
        ]
    )
    registry = build_default_chunker_registry()
    config = ChunkingConfig(target_tokens=100, overlap_tokens=15, max_tokens=200, min_tokens=5)
    chunks = registry.chunk_document(
        ChunkInput(
            content_text=rst_text,
            source_type="uploaded_doc",
            file_path="deployment.rst",
            title="Deployment Guide",
            language="rst",
        ),
        config,
    )

    assert len(chunks) == 2
    _assert_line_bounds_match_source(rst_text, chunks)
    assert chunks[0].section_path == "Deployment Guide"
    assert chunks[1].section_path == "Deployment Guide > Workers"


def test_python_java_typescript_code_chunkers_capture_imports_and_symbols() -> None:
    py_code = "\n".join(
        [
            "from __future__ import annotations",
            "import uuid",
            "",
            "class TokenService:",
            "    def issue(self, user_id: uuid.UUID) -> str:",
            "        return str(user_id)",
            "",
            "def verify_signature(payload: str) -> bool:",
            "    return bool(payload)",
        ]
    )
    java_code = "\n".join(
        [
            "package com.opspilot.auth;",
            "import java.util.UUID;",
            "",
            "public class SessionManager {",
            "    public UUID currentId() {",
            "        return UUID.randomUUID();",
            "    }",
            "}",
        ]
    )
    ts_code = "\n".join(
        [
            "import { apiClient } from './apiClient';",
            "",
            "export class AuthClient {",
            "  async login(email: string): Promise<void> {",
            "    await apiClient.post('/auth/login', { email });",
            "  }",
            "}",
        ]
    )

    registry = build_default_chunker_registry()
    config = ChunkingConfig(target_tokens=80, overlap_tokens=15, max_tokens=200, min_tokens=5)

    for fname, lang, src, expected_symbol in [
        ("auth/tokens.py", "python", py_code, "TokenService"),
        ("src/main/java/SessionManager.java", "java", java_code, "SessionManager"),
        ("src/services/auth.ts", "typescript", ts_code, "AuthClient"),
    ]:
        chunks = registry.chunk_document(
            ChunkInput(
                content_text=src,
                source_type="repo_file",
                file_path=fname,
                title=fname,
                language=lang,
            ),
            config,
        )
        assert chunks, f"Expected non-empty chunks for {fname}"
        _assert_line_bounds_match_source(src, chunks)
        assert chunks[0].chunk_kind == DocumentChunkKind.CODE_IMPORTS.value
        assert chunks[0].section_path == "imports"
        assert any(
            c.chunk_kind == DocumentChunkKind.CODE_SYMBOL.value
            and c.section_path == expected_symbol
            for c in chunks
        )


def test_long_single_line_splitting_respects_bounds_and_line_attribution() -> None:
    huge_line = " ".join(f"token_segment_{i:04d}" for i in range(600))
    registry = build_default_chunker_registry()
    config = ChunkingConfig(
        target_tokens=120,
        overlap_tokens=20,
        max_tokens=160,
        min_tokens=10,
        max_input_chars=1000,
        max_input_tokens=512,
    )
    chunks = registry.chunk_document(
        ChunkInput(
            content_text=huge_line,
            source_type="repo_file",
            file_path="dist/bundle.js",
            title="bundle.js",
            language="javascript",
        ),
        config,
    )

    assert len(chunks) > 1
    _assert_line_bounds_match_source(huge_line, chunks)
    for chunk in chunks:
        assert chunk.start_line == 1
        assert chunk.end_line == 1
        assert chunk.token_count <= 160
        assert len(chunk.content) <= 1000
        assert chunk.metadata_json.get("split_segment") is True


def test_pdf_and_docx_metadata_honesty_and_blank_input() -> None:
    registry = build_default_chunker_registry()
    config = ChunkingConfig(target_tokens=100, overlap_tokens=15, max_tokens=200, min_tokens=5)

    pdf_chunks = registry.chunk_document(
        ChunkInput(
            content_text="System Overview\n\nPgvector stores 768-dim vectors.",
            source_type="uploaded_doc",
            file_path="architecture.pdf",
            title="Architecture PDF",
            language="pdf",
            mime_type="application/pdf",
            page_count=12,
        ),
        config,
    )
    assert len(pdf_chunks) == 1
    assert pdf_chunks[0].metadata_json["document_format"] == "pdf"
    assert pdf_chunks[0].metadata_json["total_pages"] == 12
    assert pdf_chunks[0].metadata_json["page_granularity"] == "document_level"
    assert "page_number" not in pdf_chunks[0].metadata_json

    docx_chunks = registry.chunk_document(
        ChunkInput(
            content_text="Introduction paragraph.\n\nService | Owner | SLA\nAPI | Core | 99.9%",
            source_type="uploaded_doc",
            file_path="runbook.docx",
            title="Runbook DOCX",
            language="docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        config,
    )
    assert len(docx_chunks) >= 1
    assert docx_chunks[0].metadata_json["document_format"] == "docx"

    assert (
        registry.chunk_document(
            ChunkInput(
                content_text="   \n\n  ",
                source_type="uploaded_doc",
                file_path="empty.txt",
                title="Empty",
                language="txt",
            ),
            config,
        )
        == []
    )


def test_chunking_config_validation() -> None:
    with pytest.raises(ValueError, match="overlap_tokens"):
        ChunkingConfig(target_tokens=100, overlap_tokens=100)
    with pytest.raises(ValueError, match="headroom"):
        ChunkingConfig(max_tokens=8100, max_input_tokens=8192)
