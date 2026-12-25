"""Tenant-scoped SQLAlchemy 2 repository for ActionExecution and audit history persistence."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.execution import (
    ActionExecution,
    ActionExecutionAuditEvent,
    ExecutionAuditEventType,
    ExecutionStage,
    ExecutionStatus,
)
from app.models.user import User


class ExecutionRepository:
    """Strict tenant-scoped persistence queries for ActionExecution governance records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_proposal_id(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> ActionExecution | None:
        """Fetch the single ActionExecution for a proposal strictly within tenant scope."""
        stmt = select(ActionExecution).where(
            ActionExecution.organization_id == organization_id,
            ActionExecution.project_id == project_id,
            ActionExecution.proposal_id == proposal_id,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self._db.scalar(stmt)

    def get_by_id(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        execution_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> ActionExecution | None:
        """Fetch an ActionExecution strictly scoped by organization, project, and execution ID."""
        stmt = select(ActionExecution).where(
            ActionExecution.organization_id == organization_id,
            ActionExecution.project_id == project_id,
            ActionExecution.id == execution_id,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self._db.scalar(stmt)

    def get_by_id_in_org(
        self,
        organization_id: uuid.UUID,
        execution_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> ActionExecution | None:
        """Fetch an ActionExecution scoped by organization_id and execution_id."""
        stmt = select(ActionExecution).where(
            ActionExecution.organization_id == organization_id,
            ActionExecution.id == execution_id,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self._db.scalar(stmt)

    def get_for_proposal_ids(
        self,
        organization_id: uuid.UUID,
        proposal_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, ActionExecution]:
        """Batch-fetch ActionExecution records keyed by proposal_id without N+1 queries."""
        if not proposal_ids:
            return {}
        rows = self._db.scalars(
            select(ActionExecution).where(
                ActionExecution.organization_id == organization_id,
                ActionExecution.proposal_id.in_(proposal_ids),
            )
        ).all()
        return {row.proposal_id: row for row in rows}

    def create_execution(self, execution: ActionExecution) -> ActionExecution:
        """Insert a QUEUED ActionExecution and flush inside the current transaction."""
        self._db.add(execution)
        self._db.flush()
        return execution

    def next_audit_sequence_no(self, execution_id: uuid.UUID) -> int:
        """Compute strictly monotonic audit sequence number for a locked ActionExecution."""
        max_seq = self._db.scalar(
            select(func.coalesce(func.max(ActionExecutionAuditEvent.sequence_no), 0)).where(
                ActionExecutionAuditEvent.execution_id == execution_id
            )
        )
        return int(max_seq or 0) + 1

    def append_audit_event(
        self,
        *,
        execution: ActionExecution,
        event_type: ExecutionAuditEventType,
        actor_user_id: uuid.UUID | None,
        previous_status: ExecutionStatus | None,
        new_status: ExecutionStatus,
        previous_stage: ExecutionStage | None,
        new_stage: ExecutionStage,
        metadata: dict[str, Any] | None = None,
    ) -> ActionExecutionAuditEvent:
        """Append one immutable execution audit record inside the active transaction."""
        seq_no = self.next_audit_sequence_no(execution.id)
        event = ActionExecutionAuditEvent(
            organization_id=execution.organization_id,
            project_id=execution.project_id,
            execution_id=execution.id,
            proposal_id=execution.proposal_id,
            sequence_no=seq_no,
            event_type=event_type.value,
            actor_user_id=actor_user_id,
            previous_status=previous_status.value if previous_status is not None else None,
            new_status=new_status.value,
            previous_stage=previous_stage.value if previous_stage is not None else None,
            new_stage=new_stage.value,
            approved_payload_sha256=execution.approved_payload_sha256,
            metadata_json=metadata or {},
        )
        self._db.add(event)
        self._db.flush()
        return event

    def list_audit_events(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        execution_id: uuid.UUID,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[ActionExecutionAuditEvent], int]:
        """List chronological append-only audit events for a tenant-scoped execution."""
        conditions = [
            ActionExecutionAuditEvent.organization_id == organization_id,
            ActionExecutionAuditEvent.project_id == project_id,
            ActionExecutionAuditEvent.execution_id == execution_id,
        ]
        total = (
            self._db.scalar(
                select(func.count()).select_from(ActionExecutionAuditEvent).where(*conditions)
            )
            or 0
        )
        items = list(
            self._db.scalars(
                select(ActionExecutionAuditEvent)
                .where(*conditions)
                .order_by(ActionExecutionAuditEvent.sequence_no.asc())
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return items, int(total)

    def get_user_email_map(self, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
        """Batch-resolve user emails for execution and audit responses."""
        if not user_ids:
            return {}
        rows = self._db.execute(
            select(User.id, User.email).where(User.id.in_(list(user_ids)))
        ).all()
        return {row[0]: row[1] for row in rows}
