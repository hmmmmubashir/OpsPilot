"""Modular deterministic chunking pipeline and default registry."""

from __future__ import annotations

from app.ai.rag.chunking.base import (
    ChunkDraft,
    ChunkerRegistry,
    ChunkingConfig,
    ChunkInput,
    DocumentChunker,
)
from app.ai.rag.chunking.code import SourceCodeChunker
from app.ai.rag.chunking.documentation import (
    MarkdownChunker,
    RestructuredTextChunker,
    StructuredDocumentChunker,
)


def build_default_chunker_registry() -> ChunkerRegistry:
    """Return ordered chunker registry covering docs, structured uploads, and source code."""
    return ChunkerRegistry(
        strategies=[
            MarkdownChunker(),
            RestructuredTextChunker(),
            SourceCodeChunker(),
            StructuredDocumentChunker(),
        ]
    )


__all__ = [
    "ChunkDraft",
    "ChunkInput",
    "ChunkerRegistry",
    "ChunkingConfig",
    "DocumentChunker",
    "MarkdownChunker",
    "RestructuredTextChunker",
    "SourceCodeChunker",
    "StructuredDocumentChunker",
    "build_default_chunker_registry",
]
