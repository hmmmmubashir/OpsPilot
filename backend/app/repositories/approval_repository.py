"""Tenant-scoped SQLAlchemy 2 repository for ActionProposal and append-only audit persistence."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.approval import (
    ActionProposal,
    ProposalActionType,
    ProposalAuditEvent,
    ProposalAuditEventType,
    ProposalIdempotencyRecord,
    ProposalStatus,
)
from app.models.investigation import Investigation, InvestigationFinding
from app.models.repository import Repository
from app.models.user import User


class ApprovalRepository:
    """Persistence queries strictly isolated by organization_id (and project_id)."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_repository_id_for_proposal(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
    ) -> uuid.UUID | None:
        """Fetch only the parent repository_id without hydrating an ORM entity before locking."""
        stmt = select(ActionProposal.repository_id).where(
            ActionProposal.organization_id == organization_id,
            ActionProposal.project_id == project_id,
            ActionProposal.id == proposal_id,
        )
        return self._db.scalar(stmt)

    def get_by_id(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> ActionProposal | None:
        """Fetch an ActionProposal strictly scoped by organization_id and project_id."""
        stmt = select(ActionProposal).where(
            ActionProposal.organization_id == organization_id,
            ActionProposal.project_id == project_id,
            ActionProposal.id == proposal_id,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self._db.scalar(stmt)

    def create_proposal(self, proposal: ActionProposal) -> ActionProposal:
        """Persist a new ActionProposal and flush to assign server defaults."""
        self._db.add(proposal)
        self._db.flush()
        return proposal

    def list_proposals(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID | None = None,
        repository_id: uuid.UUID | None = None,
        source_investigation_id: uuid.UUID | None = None,
        status: ProposalStatus | None = None,
        action_type: ProposalActionType | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ActionProposal], int]:
        """List proposals scoped to organization_id with optional filters & pagination."""
        conditions = [ActionProposal.organization_id == organization_id]
        if project_id is not None:
            conditions.append(ActionProposal.project_id == project_id)
        if repository_id is not None:
            conditions.append(ActionProposal.repository_id == repository_id)
        if source_investigation_id is not None:
            conditions.append(ActionProposal.source_investigation_id == source_investigation_id)
        if status is not None:
            conditions.append(ActionProposal.status == status.value)
        if action_type is not None:
            conditions.append(ActionProposal.action_type == action_type.value)

        total = (
            self._db.scalar(select(func.count()).select_from(ActionProposal).where(*conditions))
            or 0
        )
        stmt = (
            select(ActionProposal)
            .where(*conditions)
            .order_by(ActionProposal.created_at.desc(), ActionProposal.id.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list(self._db.scalars(stmt).all())
        return items, int(total)

    def find_active_proposals_for_repo(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        target_branch: str | None = None,
        for_update: bool = False,
    ) -> list[ActionProposal]:
        """Fetch PENDING_APPROVAL/APPROVED proposals for a repository."""
        stmt = select(ActionProposal).where(
            ActionProposal.organization_id == organization_id,
            ActionProposal.project_id == project_id,
            ActionProposal.repository_id == repository_id,
            ActionProposal.status.in_(
                [ProposalStatus.PENDING_APPROVAL.value, ProposalStatus.APPROVED.value]
            ),
        )
        if target_branch is not None:
            stmt = stmt.where(ActionProposal.target_branch == target_branch)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list(self._db.scalars(stmt).all())

    def get_batch_context_maps(
        self,
        *,
        organization_id: uuid.UUID,
        proposals: list[ActionProposal],
        audit_events: list[ProposalAuditEvent] | None = None,
    ) -> tuple[dict[uuid.UUID, str], dict[uuid.UUID, tuple[str, str | None]]]:
        """Batch-resolve repository full names and user (email, full_name) without N+1 queries."""
        repo_ids = {p.repository_id for p in proposals}
        user_ids: set[uuid.UUID] = set()
        for p in proposals:
            if p.requested_by_user_id is not None:
                user_ids.add(p.requested_by_user_id)
            if p.reviewed_by_user_id is not None:
                user_ids.add(p.reviewed_by_user_id)
            if p.cancelled_by_user_id is not None:
                user_ids.add(p.cancelled_by_user_id)
        for ev in audit_events or []:
            if ev.actor_user_id is not None:
                user_ids.add(ev.actor_user_id)

        repo_map: dict[uuid.UUID, str] = {}
        if repo_ids:
            repo_rows = self._db.execute(
                select(Repository.id, Repository.full_name).where(
                    Repository.organization_id == organization_id,
                    Repository.id.in_(repo_ids),
                )
            ).all()
            repo_map = {row[0]: row[1] for row in repo_rows}

        user_map: dict[uuid.UUID, tuple[str, str | None]] = {}
        if user_ids:
            user_rows = self._db.execute(
                select(User.id, User.email, User.full_name).where(User.id.in_(user_ids))
            ).all()
            user_map = {row[0]: (row[1], row[2]) for row in user_rows}

        return repo_map, user_map

    def get_provenance_context_maps(
        self,
        *,
        organization_id: uuid.UUID,
        proposals: list[ActionProposal],
        include_findings: bool = False,
    ) -> tuple[
        dict[uuid.UUID, tuple[str, str]],
        dict[tuple[uuid.UUID, uuid.UUID], InvestigationFinding],
    ]:
        """Batch-resolve source Investigation summaries and linked InvestigationFinding rows."""
        inv_ids = {
            p.source_investigation_id for p in proposals if p.source_investigation_id is not None
        }
        investigation_map: dict[uuid.UUID, tuple[str, str]] = {}
        finding_map: dict[tuple[uuid.UUID, uuid.UUID], InvestigationFinding] = {}
        if not inv_ids:
            return investigation_map, finding_map

        inv_rows = self._db.execute(
            select(Investigation.id, Investigation.question, Investigation.status).where(
                Investigation.organization_id == organization_id,
                Investigation.id.in_(inv_ids),
            )
        ).all()
        investigation_map = {row[0]: (row[1], row[2]) for row in inv_rows}

        if include_findings:
            finding_ids: set[uuid.UUID] = set()
            for p in proposals:
                for raw_fid in (p.payload_json or {}).get("finding_ids") or []:
                    try:
                        finding_ids.add(uuid.UUID(str(raw_fid)))
                    except (ValueError, TypeError):
                        continue
            if finding_ids:
                findings = self._db.scalars(
                    select(InvestigationFinding)
                    .where(
                        InvestigationFinding.organization_id == organization_id,
                        InvestigationFinding.investigation_id.in_(inv_ids),
                        InvestigationFinding.id.in_(finding_ids),
                    )
                    .order_by(InvestigationFinding.finding_order.asc())
                ).all()
                finding_map = {(f.investigation_id, f.id): f for f in findings}

        return investigation_map, finding_map

    def next_audit_sequence_no(self, proposal_id: uuid.UUID) -> int:
        """Compute next strictly monotonic audit sequence number for a locked proposal."""
        max_seq = self._db.scalar(
            select(func.coalesce(func.max(ProposalAuditEvent.sequence_no), 0)).where(
                ProposalAuditEvent.proposal_id == proposal_id
            )
        )
        return int(max_seq or 0) + 1

    def append_audit_event(
        self,
        *,
        proposal: ActionProposal,
        event_type: ProposalAuditEventType,
        actor_user_id: uuid.UUID | None,
        previous_status: ProposalStatus | None,
        new_status: ProposalStatus,
        decision_metadata: dict[str, Any] | None = None,
    ) -> ProposalAuditEvent:
        """Append one immutable audit event inside the current transaction."""
        seq_no = self.next_audit_sequence_no(proposal.id)
        event = ProposalAuditEvent(
            organization_id=proposal.organization_id,
            project_id=proposal.project_id,
            proposal_id=proposal.id,
            sequence_no=seq_no,
            event_type=event_type.value,
            actor_user_id=actor_user_id,
            previous_status=previous_status.value if previous_status is not None else None,
            new_status=new_status.value,
            payload_sha256=proposal.payload_sha256,
            decision_metadata_json=decision_metadata or {},
        )
        self._db.add(event)
        self._db.flush()
        return event

    def list_audit_events(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ProposalAuditEvent], int]:
        """List chronological append-only audit events for a tenant-scoped proposal."""
        conditions = [
            ProposalAuditEvent.organization_id == organization_id,
            ProposalAuditEvent.project_id == project_id,
            ProposalAuditEvent.proposal_id == proposal_id,
        ]
        total = (
            self._db.scalar(select(func.count()).select_from(ProposalAuditEvent).where(*conditions))
            or 0
        )
        stmt = (
            select(ProposalAuditEvent)
            .where(*conditions)
            .order_by(ProposalAuditEvent.sequence_no.asc())
            .limit(limit)
            .offset(offset)
        )
        return list(self._db.scalars(stmt).all()), int(total)

    def get_idempotency_record(
        self,
        *,
        proposal_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        operation: str,
        idempotency_key: str,
    ) -> ProposalIdempotencyRecord | None:
        """Look up a previously recorded decision/transition idempotency record."""
        stmt = select(ProposalIdempotencyRecord).where(
            ProposalIdempotencyRecord.proposal_id == proposal_id,
            ProposalIdempotencyRecord.actor_user_id == actor_user_id,
            ProposalIdempotencyRecord.operation == operation,
            ProposalIdempotencyRecord.idempotency_key == idempotency_key,
        )
        return self._db.scalar(stmt)

    def create_idempotency_record(
        self,
        *,
        proposal: ActionProposal,
        actor_user_id: uuid.UUID,
        operation: str,
        idempotency_key: str,
        request_digest: str,
        recorded_status: str,
    ) -> ProposalIdempotencyRecord:
        """Persist a new idempotency key record bound to the locked proposal transaction."""
        record = ProposalIdempotencyRecord(
            organization_id=proposal.organization_id,
            project_id=proposal.project_id,
            proposal_id=proposal.id,
            actor_user_id=actor_user_id,
            operation=operation,
            idempotency_key=idempotency_key,
            request_digest=request_digest,
            recorded_status=recorded_status,
        )
        self._db.add(record)
        self._db.flush()
        return record
