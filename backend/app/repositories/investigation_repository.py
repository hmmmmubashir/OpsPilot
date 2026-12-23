"""Tenant-scoped SQLAlchemy 2 repository for OpsPilot investigation persistence."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import case, delete, func, select
from sqlalchemy.orm import Session, selectinload

from app.ai.agents.contracts import FinalInvestigationOutcome, SupportClassification
from app.models.ingestion_job import IngestionJob, IngestionJobType
from app.models.investigation import (
    Investigation,
    InvestigationAgentStep,
    InvestigationEvent,
    InvestigationEventType,
    InvestigationEvidence,
    InvestigationFinding,
    InvestigationStatus,
)

_ALLOWLISTED_EVENT_METADATA_KEYS = frozenset(
    {
        "duration_ms",
        "tool_calls_count",
        "evidence_count",
        "finding_count",
        "supported_finding_count",
        "error_code",
        "attempt_count",
        "resolved_commit_sha",
    }
)


def _sanitize_event_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Filter event metadata strictly to allowlisted primitive diagnostic fields."""
    if not metadata:
        return {}
    clean: dict[str, Any] = {}
    for key, value in metadata.items():
        if key not in _ALLOWLISTED_EVENT_METADATA_KEYS:
            continue
        if isinstance(value, (str, int, float, bool)):
            clean[key] = value
    return clean


def _utcnow() -> datetime:
    return datetime.now(UTC)


class InvestigationRepository:
    """Persistence operations strictly isolated by organization_id and project_id."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_id(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        *,
        load_details: bool = False,
        for_update: bool = False,
    ) -> Investigation | None:
        """Fetch an Investigation strictly scoped to organization_id and project_id."""
        stmt = select(Investigation).where(
            Investigation.organization_id == organization_id,
            Investigation.project_id == project_id,
            Investigation.id == investigation_id,
        )
        if load_details:
            stmt = stmt.options(
                selectinload(Investigation.evidence_items),
                selectinload(Investigation.findings),
                selectinload(Investigation.agent_steps),
                selectinload(Investigation.events),
                selectinload(Investigation.ingestion_jobs),
            )
        if for_update:
            stmt = stmt.with_for_update()
        return self._db.scalar(stmt)

    def create_investigation(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        created_by_user_id: uuid.UUID | None,
        question: str,
        source_scope: str = "all",
        repository_id: uuid.UUID | None = None,
        snapshot_id: uuid.UUID | None = None,
    ) -> Investigation:
        """Create a new queued Investigation record."""
        investigation = Investigation(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            snapshot_id=snapshot_id,
            created_by_user_id=created_by_user_id,
            question=question,
            source_scope=source_scope,
            status=InvestigationStatus.QUEUED.value,
        )
        self._db.add(investigation)
        self._db.flush()
        return investigation

    def list_project_investigations(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        *,
        status: InvestigationStatus | None = None,
        repository_id: uuid.UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Investigation], int]:
        """List project investigations newest-first paired with total count."""
        conditions = [
            Investigation.organization_id == organization_id,
            Investigation.project_id == project_id,
        ]
        if status is not None:
            conditions.append(Investigation.status == status.value)
        if repository_id is not None:
            conditions.append(Investigation.repository_id == repository_id)

        total = int(self._db.scalar(select(func.count(Investigation.id)).where(*conditions)) or 0)
        items = list(
            self._db.scalars(
                select(Investigation)
                .where(*conditions)
                .options(selectinload(Investigation.ingestion_jobs))
                .order_by(Investigation.created_at.desc(), Investigation.id.desc())
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return items, total

    def get_latest_job_for_investigation(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
    ) -> IngestionJob | None:
        """Return newest IngestionJob linked to an investigation."""
        stmt = (
            select(IngestionJob)
            .where(
                IngestionJob.organization_id == organization_id,
                IngestionJob.project_id == project_id,
                IngestionJob.investigation_id == investigation_id,
                IngestionJob.job_type == IngestionJobType.INVESTIGATION.value,
            )
            .order_by(IngestionJob.created_at.desc(), IngestionJob.id.desc())
            .limit(1)
        )
        return self._db.scalar(stmt)

    def mark_running(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        *,
        started_at: datetime | None = None,
    ) -> Investigation | None:
        """Transition investigation to running and clear prior partial child artifacts safely."""
        inv = self.get_by_id(organization_id, project_id, investigation_id)
        if inv is None:
            return None
        inv.status = InvestigationStatus.RUNNING.value
        inv.started_at = inv.started_at or started_at or _utcnow()
        inv.completed_at = None
        inv.error_code = None
        inv.error_message = None
        self._db.flush()
        return inv

    def mark_queued_for_retry(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        clear_previous_output: bool = False,
    ) -> Investigation | None:
        """Reset an investigation to queued cleanly during automatic or manual retry."""
        inv = self.get_by_id(organization_id, project_id, investigation_id)
        if inv is None:
            return None
        inv.status = InvestigationStatus.QUEUED.value
        inv.error_code = error_code
        inv.error_message = error_message
        if clear_previous_output:
            inv.started_at = None
            inv.completed_at = None
            inv.plan_json = None
            inv.report_json = None
            inv.final_report_md = None
            inv.uncertainties_json = []
            inv.warnings_json = []
            inv.execution_metadata_json = {}
            self._clear_child_artifacts(organization_id, project_id, investigation_id)
        self._db.flush()
        return inv

    def mark_failed(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        *,
        error_code: str,
        error_message: str,
        completed_at: datetime | None = None,
    ) -> Investigation | None:
        """Mark an investigation terminal failed with sanitized diagnostics."""
        inv = self.get_by_id(organization_id, project_id, investigation_id)
        if inv is None:
            return None
        inv.status = InvestigationStatus.FAILED.value
        inv.error_code = error_code
        inv.error_message = error_message
        inv.completed_at = completed_at or _utcnow()
        self._db.flush()
        return inv

    def replace_execution_results(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        outcome: FinalInvestigationOutcome,
        *,
        completed_at: datetime | None = None,
    ) -> Investigation | None:
        """Idempotently persist complete evidence, validated findings, steps, and report."""
        inv = self.get_by_id(organization_id, project_id, investigation_id)
        if inv is None:
            return None

        self._clear_child_artifacts(organization_id, project_id, investigation_id)

        inv.status = (
            InvestigationStatus.PARTIAL.value
            if outcome.status == "partial"
            else InvestigationStatus.COMPLETED.value
        )
        inv.resolved_snapshot_id = (
            outcome.resolved_snapshot_id if inv.repository_id is not None else None
        )
        inv.resolved_commit_sha = outcome.resolved_commit_sha
        inv.plan_json = outcome.plan.model_dump(mode="json")
        inv.report_json = {
            "executive_summary": outcome.executive_summary,
            "reasoning_summary": outcome.reasoning_summary,
        }
        inv.final_report_md = outcome.final_report_md
        inv.uncertainties_json = list(outcome.uncertainties_and_limitations)
        inv.execution_metadata_json = dict(outcome.execution_metadata)
        inv.warnings_json = list(outcome.warnings)
        inv.error_code = None
        inv.error_message = None
        inv.completed_at = completed_at or _utcnow()

        for item in outcome.evidence_catalog:
            self._db.add(
                InvestigationEvidence(
                    organization_id=organization_id,
                    project_id=project_id,
                    investigation_id=investigation_id,
                    evidence_ref=item.evidence_ref,
                    document_id=item.document_id,
                    document_version_id=item.document_version_id,
                    document_chunk_id=item.chunk_id,
                    repository_id=item.repository_id,
                    repository_snapshot_id=item.repository_snapshot_id,
                    file_path=item.file_path,
                    source_type=item.source_type,
                    language=item.language,
                    start_line=item.start_line,
                    end_line=item.end_line,
                    commit_sha=item.commit_sha or item.document_version_commit_sha,
                    git_blob_sha=item.git_blob_sha,
                    excerpt=item.excerpt,
                    rrf_score=item.rrf_score,
                    retrieval_lanes_json=list(item.retrieval_lanes),
                    matched_entity_ids_json=[str(x) for x in item.matched_entity_ids],
                    matched_relationship_ids_json=[str(x) for x in item.matched_relationship_ids],
                )
            )

        for finding in outcome.findings:
            self._db.add(
                InvestigationFinding(
                    organization_id=organization_id,
                    project_id=project_id,
                    investigation_id=investigation_id,
                    finding_order=finding.finding_order,
                    title=finding.title,
                    finding_type=finding.finding_type,
                    support_status=finding.support_status.value,
                    severity=finding.severity,
                    confidence_score=finding.confidence_score,
                    statement=finding.statement,
                    observed_facts_json=list(finding.observed_facts),
                    inferred_explanations_json=list(finding.inferred_explanations),
                    verification_notes=finding.verification_notes,
                    citations_json=[c.model_dump(mode="json") for c in finding.validated_citations],
                )
            )

        for step in outcome.agent_steps:
            self._db.add(
                InvestigationAgentStep(
                    organization_id=organization_id,
                    project_id=project_id,
                    investigation_id=investigation_id,
                    step_order=step.step_order,
                    agent_name=step.agent_name,
                    iteration_number=step.iteration_number,
                    status=step.status,
                    summary=step.summary,
                    tool_calls_count=step.tool_calls_count,
                    prompt_tokens=step.prompt_tokens,
                    completion_tokens=step.completion_tokens,
                    duration_ms=step.duration_ms,
                    warnings_json=list(step.warnings),
                )
            )

        self._db.flush()
        return inv

    def _clear_child_artifacts(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
    ) -> None:
        """Delete child evidence, findings, and step rows for idempotent execution/retry."""
        for model in (
            InvestigationFinding,
            InvestigationEvidence,
            InvestigationAgentStep,
        ):
            self._db.execute(
                delete(model).where(
                    model.organization_id == organization_id,
                    model.project_id == project_id,
                    model.investigation_id == investigation_id,
                )
            )

    def append_event(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        *,
        event_type: InvestigationEventType | str,
        status: str,
        message: str,
        agent_name: str | None = None,
        iteration_number: int = 0,
        metadata_json: dict[str, Any] | None = None,
    ) -> InvestigationEvent | None:
        """Persist a monotonically ordered, allowlisted investigation progress event."""
        inv_exists = self._db.scalar(
            select(Investigation.id)
            .where(
                Investigation.organization_id == organization_id,
                Investigation.project_id == project_id,
                Investigation.id == investigation_id,
            )
            .with_for_update()
        )
        if inv_exists is None:
            return None

        current_max = int(
            self._db.scalar(
                select(func.coalesce(func.max(InvestigationEvent.sequence_no), 0)).where(
                    InvestigationEvent.investigation_id == investigation_id
                )
            )
            or 0
        )
        ev_type_val = (
            event_type.value if isinstance(event_type, InvestigationEventType) else str(event_type)
        )
        clean_msg = " ".join(message.split())[:500]
        event = InvestigationEvent(
            organization_id=organization_id,
            project_id=project_id,
            investigation_id=investigation_id,
            sequence_no=current_max + 1,
            event_type=ev_type_val,
            agent_name=agent_name,
            iteration_number=max(0, iteration_number),
            status=status,
            message=clean_msg,
            metadata_json=_sanitize_event_metadata(metadata_json),
        )
        self._db.add(event)
        self._db.flush()
        return event

    def list_events_after(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        *,
        after_sequence: int = 0,
        limit: int = 100,
    ) -> list[InvestigationEvent]:
        """Fetch bounded durable progress events strictly after after_sequence."""
        stmt = (
            select(InvestigationEvent)
            .where(
                InvestigationEvent.organization_id == organization_id,
                InvestigationEvent.project_id == project_id,
                InvestigationEvent.investigation_id == investigation_id,
                InvestigationEvent.sequence_no > after_sequence,
            )
            .order_by(InvestigationEvent.sequence_no.asc())
            .limit(limit)
        )
        return list(self._db.scalars(stmt).all())

    def get_summary_counts(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, tuple[int, int, int, str | None]]:
        """Batch-load (evidence_count, finding_count, supported_count, stage) without N+1."""
        if not investigation_ids:
            return {}

        ev_rows = self._db.execute(
            select(InvestigationEvidence.investigation_id, func.count(InvestigationEvidence.id))
            .where(
                InvestigationEvidence.organization_id == organization_id,
                InvestigationEvidence.project_id == project_id,
                InvestigationEvidence.investigation_id.in_(investigation_ids),
            )
            .group_by(InvestigationEvidence.investigation_id)
        ).all()
        ev_map = {row[0]: int(row[1]) for row in ev_rows}

        f_rows = self._db.execute(
            select(
                InvestigationFinding.investigation_id,
                func.count(InvestigationFinding.id),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                InvestigationFinding.support_status
                                == SupportClassification.SUPPORTED.value,
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ),
            )
            .where(
                InvestigationFinding.organization_id == organization_id,
                InvestigationFinding.project_id == project_id,
                InvestigationFinding.investigation_id.in_(investigation_ids),
            )
            .group_by(InvestigationFinding.investigation_id)
        ).all()
        finding_map = {row[0]: (int(row[1]), int(row[2] or 0)) for row in f_rows}

        latest_seq_sub = (
            select(
                InvestigationEvent.investigation_id,
                func.max(InvestigationEvent.sequence_no).label("max_seq"),
            )
            .where(
                InvestigationEvent.organization_id == organization_id,
                InvestigationEvent.project_id == project_id,
                InvestigationEvent.investigation_id.in_(investigation_ids),
                InvestigationEvent.agent_name.is_not(None),
            )
            .group_by(InvestigationEvent.investigation_id)
            .subquery()
        )
        stage_rows = self._db.execute(
            select(InvestigationEvent.investigation_id, InvestigationEvent.agent_name).join(
                latest_seq_sub,
                (InvestigationEvent.investigation_id == latest_seq_sub.c.investigation_id)
                & (InvestigationEvent.sequence_no == latest_seq_sub.c.max_seq),
            )
        ).all()
        stage_map = {row[0]: row[1] for row in stage_rows}

        result: dict[uuid.UUID, tuple[int, int, int, str | None]] = {}
        for iid in investigation_ids:
            f_cnt, s_cnt = finding_map.get(iid, (0, 0))
            result[iid] = (ev_map.get(iid, 0), f_cnt, s_cnt, stage_map.get(iid))
        return result
