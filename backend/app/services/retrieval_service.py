"""Tenant-scoped application service wrapping OpsPilot's Hybrid Retrieval Engine."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from app.ai.rag.embeddings import EmbeddingProvider
from app.ai.retrieval import RetrievalOrchestrator, RetrievalResult, SourceScope
from app.core.config import Settings
from app.models.organization import Organization


class RetrievalService:
    """Orchestrates authorized project knowledge search requests without triggering indexing."""

    def __init__(
        self,
        db: Session,
        *,
        settings: Settings,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._orchestrator = RetrievalOrchestrator(
            db,
            settings=settings,
            embedding_provider=embedding_provider,
        )

    def search_project_knowledge(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        *,
        query: str,
        limit: int | None = None,
        repository_id: uuid.UUID | None = None,
        snapshot_id: uuid.UUID | None = None,
        source_scope: SourceScope = "all",
        language: str | None = None,
        path_prefix: str | None = None,
    ) -> RetrievalResult:
        """Execute version-pinned hybrid retrieval strictly inside the authorized org."""
        return self._orchestrator.search(
            organization_id=organization.id,
            project_id=project_id,
            query=query,
            limit=limit,
            repository_id=repository_id,
            snapshot_id=snapshot_id,
            source_scope=source_scope,
            language=language,
            path_prefix=path_prefix,
        )
