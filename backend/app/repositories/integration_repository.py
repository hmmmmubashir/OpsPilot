"""Data-access repository for organization-scoped Integration records."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.integration import Integration, IntegrationProvider, IntegrationStatus
from app.models.repository import Repository


class IntegrationRepository:
    """Encapsulates tenant-scoped persistence queries for Integration rows."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_org_and_id(
        self,
        organization_id: uuid.UUID,
        integration_id: uuid.UUID,
    ) -> Integration | None:
        """Retrieve an integration strictly scoped by (organization_id, id)."""
        stmt = select(Integration).where(
            Integration.organization_id == organization_id,
            Integration.id == integration_id,
        )
        return self._session.scalar(stmt)

    def get_by_org_and_installation(
        self,
        organization_id: uuid.UUID,
        installation_id: int,
        provider: IntegrationProvider = IntegrationProvider.GITHUB,
    ) -> Integration | None:
        """Look up an integration by (organization_id, provider, installation_id)."""
        stmt = select(Integration).where(
            Integration.organization_id == organization_id,
            Integration.provider == provider.value,
            Integration.installation_id == installation_id,
        )
        return self._session.scalar(stmt)

    def list_with_repository_counts(
        self,
        organization_id: uuid.UUID,
    ) -> list[tuple[Integration, int]]:
        """List org integrations with linked repository counts in a single SQL query."""
        repo_count_expr = func.count(Repository.id).label("repository_count")
        stmt = (
            select(Integration, repo_count_expr)
            .outerjoin(
                Repository,
                (Repository.organization_id == Integration.organization_id)
                & (Repository.integration_id == Integration.id),
            )
            .where(Integration.organization_id == organization_id)
            .group_by(Integration.id)
            .order_by(Integration.created_at.desc())
        )
        rows = self._session.execute(stmt).all()
        return [(row[0], int(row[1])) for row in rows]

    def count_linked_repositories(
        self,
        organization_id: uuid.UUID,
        integration_id: uuid.UUID,
    ) -> int:
        """Return count of repositories linked to a given integration inside an org."""
        stmt = select(func.count(Repository.id)).where(
            Repository.organization_id == organization_id,
            Repository.integration_id == integration_id,
        )
        return int(self._session.scalar(stmt) or 0)

    def upsert_github_installation(
        self,
        *,
        organization_id: uuid.UUID,
        installation_id: int,
        external_account_id: int,
        external_account_login: str,
        external_account_type: str,
        repository_selection: str,
        permissions_json: dict[str, Any],
        status: IntegrationStatus,
        connected_by_user_id: uuid.UUID,
        validated_at: datetime,
    ) -> Integration:
        """Insert or update a GitHub App installation record inside an organization."""
        existing = self.get_by_org_and_installation(
            organization_id=organization_id,
            installation_id=installation_id,
            provider=IntegrationProvider.GITHUB,
        )
        if existing is not None:
            existing.external_account_id = external_account_id
            existing.external_account_login = external_account_login
            existing.external_account_type = external_account_type
            existing.repository_selection = repository_selection
            existing.permissions_json = permissions_json
            existing.status = status.value
            existing.connected_by_user_id = connected_by_user_id
            existing.last_validated_at = validated_at
            self._session.flush()
            return existing

        record = Integration(
            organization_id=organization_id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=installation_id,
            external_account_id=external_account_id,
            external_account_login=external_account_login,
            external_account_type=external_account_type,
            repository_selection=repository_selection,
            permissions_json=permissions_json,
            status=status.value,
            connected_by_user_id=connected_by_user_id,
            last_validated_at=validated_at,
        )
        self._session.add(record)
        self._session.flush()
        return record

    def update_status(
        self,
        integration: Integration,
        *,
        status: IntegrationStatus,
        validated_at: datetime | None = None,
    ) -> Integration:
        """Update integration status and optional last_validated_at timestamp."""
        integration.status = status.value
        if validated_at is not None:
            integration.last_validated_at = validated_at
        self._session.flush()
        return integration

    def delete(self, integration: Integration) -> None:
        """Delete an integration (connected repositories preserve metadata via SET NULL)."""
        self._session.delete(integration)
        self._session.flush()
