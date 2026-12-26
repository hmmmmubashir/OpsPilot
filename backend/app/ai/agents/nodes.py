"""Specialized investigation agent implementations and deterministic report synthesis."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from typing import Any, TypedDict

from app.ai.agents.contracts import (
    AgentStepRecord,
    AnalystOutput,
    FinalInvestigationOutcome,
    InvestigationBounds,
    InvestigationReportDraft,
    InvestigationScope,
    PlannedSearchQuery,
    PlannerOutput,
    RetrievalTraceRecord,
    SupportClassification,
    ValidatedFinding,
    VerifierOutput,
)
from app.ai.agents.evidence import DeterministicCitationValidator, EvidenceCatalog
from app.ai.llm.base import (
    LLMGenerationMetadata,
    LLMProviderUnavailableError,
    LLMResponseValidationError,
    LLMTimeoutError,
    StructuredLLMProvider,
)
from app.ai.prompts.investigation_prompts import (
    ANALYST_SYSTEM_PROMPT,
    PLANNER_SYSTEM_PROMPT,
    REPORT_COMPOSER_SYSTEM_PROMPT,
    VERIFIER_SYSTEM_PROMPT,
    format_evidence_catalog_for_prompt,
    sanitize_untrusted_text,
)
from app.ai.rag.embeddings import estimate_token_count
from app.ai.retrieval.models import (
    RetrievalAllLanesFailedError,
    RetrievalError,
    RetrievalSnapshotIncompleteError,
)
from app.models.organization import Organization
from app.services.retrieval_service import RetrievalService

logger = logging.getLogger(__name__)


class InvestigationExecutionError(RuntimeError):
    """Structured domain failure raised when an investigation cannot complete validly."""

    def __init__(self, error_code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.retryable = retryable


class InvestigationGraphState(TypedDict, total=False):
    """Typed LangGraph state flowing deterministically across bounded investigation nodes."""

    question: str
    scope: InvestigationScope
    bounds: InvestigationBounds
    started_monotonic: float
    step_counter: int
    research_iterations: int
    retrieval_calls_used: int
    executed_queries: list[str]
    pending_queries: list[PlannedSearchQuery]
    pinned_snapshot_id: uuid.UUID | None
    pinned_commit_sha: str | None
    plan: PlannerOutput
    analyst_output: AnalystOutput
    verifier_output: VerifierOutput
    verified_reviews_json: list[dict[str, object]]
    report_draft: InvestigationReportDraft
    validated_findings: list[ValidatedFinding]
    uncertainties: list[str]
    final_report_md: str
    warnings: list[str]
    agent_steps: list[AgentStepRecord]
    retrieval_traces: list[RetrievalTraceRecord]
    total_prompt_tokens: int
    total_completion_tokens: int
    llm_call_count: int
    status: str


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


def render_canonical_report_markdown(
    *,
    question: str,
    scope: InvestigationScope,
    resolved_commit_sha: str | None,
    executive_summary: str,
    findings: Sequence[ValidatedFinding],
    uncertainties: Sequence[str],
    catalog: EvidenceCatalog,
) -> str:
    """Render grounded Markdown report citing strictly validated EvidenceCatalog references."""
    lines: list[str] = [
        "# Investigation Report",
        "",
        f"**Question:** {question}",
        f"**Source Scope:** `{scope.source_scope}`",
    ]
    if resolved_commit_sha:
        lines.append(f"**Pinned Commit SHA:** `{resolved_commit_sha}`")
    lines.extend(["", "## Executive Summary", "", executive_summary, ""])

    supported = [f for f in findings if f.support_status == SupportClassification.SUPPORTED]
    partial_or_hyp = [
        f
        for f in findings
        if f.support_status == SupportClassification.PARTIALLY_SUPPORTED
        or (
            f.finding_type in {"hypothesis", "inference"}
            and f.support_status
            not in {SupportClassification.UNSUPPORTED, SupportClassification.CONTRADICTED}
        )
    ]
    unsupported = [
        f
        for f in findings
        if f.support_status
        in {SupportClassification.UNSUPPORTED, SupportClassification.CONTRADICTED}
    ]

    def _append_finding(f: ValidatedFinding) -> None:
        lines.append(
            f"### {f.title} "
            f"(`{f.support_status.value}` | `{f.finding_type}` | "
            f"confidence `{f.confidence_score:.2f}`)"
        )
        lines.append("")
        lines.append(f.statement)
        if f.observed_facts:
            lines.append("")
            lines.append("**Observed Facts:**")
            for fact in f.observed_facts:
                lines.append(f"- {fact}")
        if f.inferred_explanations:
            lines.append("")
            lines.append("**Inferred Explanations:**")
            for inf in f.inferred_explanations:
                lines.append(f"- {inf}")
        if f.validated_citations:
            lines.append("")
            lines.append("**Evidence Citations:**")
            for cite in f.validated_citations:
                commit_note = f" @ `{cite.commit_sha[:12]}`" if cite.commit_sha else ""
                note = f" — {cite.relevance_note}" if cite.relevance_note else ""
                lines.append(
                    f"- `[{cite.evidence_ref}]` `{cite.file_path}`:"
                    f"`{cite.start_line}-{cite.end_line}`{commit_note}{note}"
                )
        if f.verification_notes:
            lines.append("")
            lines.append(f"**Verification:** {f.verification_notes}")
        lines.append("")

    if supported:
        lines.extend(["## Verified Findings (Supported)", ""])
        for finding in supported:
            _append_finding(finding)

    remaining_hyp = [f for f in partial_or_hyp if f not in supported]
    if remaining_hyp:
        lines.extend(["## Hypotheses & Partial Explanations", ""])
        for finding in remaining_hyp:
            _append_finding(finding)

    if unsupported:
        lines.extend(["## Rejected / Contradicted Claims", ""])
        for finding in unsupported:
            _append_finding(finding)

    if uncertainties:
        lines.extend(["## Uncertainties & Limitations", ""])
        for item in uncertainties:
            lines.append(f"- {item}")
        lines.append("")

    lines.extend(["## Evidence Catalogue", ""])
    if catalog.items:
        for item in catalog.items:
            commit_part = f" (`{item.commit_sha[:12]}`)" if item.commit_sha else ""
            lines.append(
                f"- `{item.evidence_ref}`: `{item.file_path}` lines "
                f"`{item.start_line}-{item.end_line}`{commit_part} "
                f"[{', '.join(item.retrieval_lanes) or item.source_type}]"
            )
    else:
        lines.append("- No supporting repository or documentation evidence matched this query.")

    return "\n".join(lines).strip() + "\n"


ProgressCallback = Callable[[str, str | None, int, str, str, dict[str, Any]], None]


class InvestigationAgentSuite:
    """Coordinated read-only LangGraph node suite bound to a single tenant & snapshot scope."""

    def __init__(
        self,
        *,
        organization: Organization,
        retrieval_service: RetrievalService,
        llm_provider: StructuredLLMProvider,
        scope: InvestigationScope,
        bounds: InvestigationBounds,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        self._organization = organization
        self._retrieval = retrieval_service
        self._llm = llm_provider
        self._scope = scope
        self._bounds = bounds
        self._progress_callback = progress_callback
        self._catalog = EvidenceCatalog(
            scope=scope,
            max_items=bounds.max_evidence_items,
            max_excerpt_chars=max(512, bounds.max_context_chars // 4),
        )
        self._validator = DeterministicCitationValidator()

    def _emit_progress(
        self,
        event_type: str,
        agent_name: str | None,
        iteration_number: int,
        status: str,
        message: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if self._progress_callback is None:
            return
        try:
            self._progress_callback(
                event_type,
                agent_name,
                iteration_number,
                status,
                message,
                metadata or {},
            )
        except Exception:
            logger.warning("Progress callback failed for event_type=%s", event_type, exc_info=True)

    def _run_stage(
        self,
        *,
        agent_name: str,
        iteration_number: int,
        start_message: str,
        fn: Callable[[], dict[str, object]],
    ) -> dict[str, object]:
        self._emit_progress("agent.started", agent_name, iteration_number, "running", start_message)
        try:
            update_dict = fn()
        except InvestigationExecutionError as exc:
            self._emit_progress(
                "agent.failed",
                agent_name,
                iteration_number,
                "failed",
                str(exc),
                {"error_code": exc.error_code},
            )
            raise
        steps = update_dict.get("agent_steps")
        if isinstance(steps, list) and steps:
            last = steps[-1]
            if isinstance(last, AgentStepRecord):
                self._emit_progress(
                    "agent.completed",
                    agent_name,
                    last.iteration_number,
                    last.status,
                    last.summary,
                    {
                        "duration_ms": last.duration_ms,
                        "tool_calls_count": last.tool_calls_count,
                    },
                )
        return update_dict

    @property
    def catalog(self) -> EvidenceCatalog:
        return self._catalog

    def _check_deadline(self, state: InvestigationGraphState, phase: str) -> None:
        started = state.get("started_monotonic", time.monotonic())
        if (time.monotonic() - started) > self._bounds.max_duration_seconds:
            raise InvestigationExecutionError(
                "investigation_timeout",
                f"Investigation exceeded {self._bounds.max_duration_seconds}s budget at {phase}.",
                retryable=True,
            )

    def _safe_prompt_token_budget(self) -> int:
        """Conservative prompt token limit keeping system instructions & output headroom safe."""
        ctx = max(1024, self._llm.context_window)
        reserved = min(1600, max(512, int(ctx * 0.39)))
        return max(384, ctx - reserved)

    def _fit_prompt_with_evidence(
        self,
        *,
        system_prompt: str,
        prompt_builder: Callable[[str], str],
        initial_chars: int,
    ) -> tuple[str, bool]:
        """Deterministically shrink evidence context if needed without clipping instructions."""
        budget = self._safe_prompt_token_budget()
        items = self._catalog.to_prompt_dicts()
        ctx_chars = max(512, initial_chars)
        trimmed = False

        # Step 1: reduce character budget monotonically down to 512 chars.
        while True:
            evidence_block = format_evidence_catalog_for_prompt(items, max_context_chars=ctx_chars)
            candidate = prompt_builder(evidence_block)
            est = estimate_token_count(system_prompt) + estimate_token_count(candidate) + 64
            if est <= budget:
                return candidate, trimmed
            if ctx_chars <= 512:
                break
            next_chars = max(512, int(ctx_chars * 0.65))
            if next_chars >= ctx_chars:
                next_chars = max(512, ctx_chars - 256)
            ctx_chars = next_chars
            trimmed = True

        # Step 2: reduce trailing evidence items while keeping highest-ranked items first.
        for count in range(len(items) - 1, -1, -1):
            trimmed = True
            subset = items[:count]
            evidence_block = (
                format_evidence_catalog_for_prompt(subset, max_context_chars=512)
                if subset
                else "(Evidence omitted deterministically to preserve prompt instruction budget.)"
            )
            candidate = prompt_builder(evidence_block)
            est = estimate_token_count(system_prompt) + estimate_token_count(candidate) + 64
            if est <= budget:
                return candidate, True

        return prompt_builder(
            "(Evidence omitted deterministically to preserve prompt instruction budget.)"
        ), True

    def _call_llm_bounded(
        self,
        *,
        agent_name: str,
        step_order: int,
        system_prompt: str,
        user_prompt: str,
        schema: type,
    ) -> tuple[object, LLMGenerationMetadata]:
        attempts = self._bounds.max_agent_retries + 1
        last_validation: LLMResponseValidationError | None = None
        for attempt in range(attempts):
            try:
                return self._llm.generate_structured(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    response_schema=schema,
                    agent_name=agent_name,
                    step_index=step_order + attempt,
                )
            except LLMProviderUnavailableError as exc:
                raise InvestigationExecutionError(
                    "llm_provider_unavailable",
                    str(exc),
                    retryable=True,
                ) from exc
            except LLMTimeoutError as exc:
                raise InvestigationExecutionError(
                    "llm_timeout",
                    str(exc),
                    retryable=True,
                ) from exc
            except LLMResponseValidationError as exc:
                last_validation = exc
                logger.warning(
                    "Structured output validation failed agent=%s attempt=%d/%d: %s",
                    agent_name,
                    attempt + 1,
                    attempts,
                    exc,
                )
        raise InvestigationExecutionError(
            "llm_output_invalid",
            f"Agent '{agent_name}' returned invalid structured output after {attempts} attempt(s): "
            f"{last_validation}",
            retryable=False,
        )

    def validate_request_node(self, state: InvestigationGraphState) -> dict[str, object]:
        """Validate question bounds and initialize immutable run state with progress events."""
        return self._run_stage(
            agent_name="request_validator",
            iteration_number=0,
            start_message="Validating investigation question and immutable scope.",
            fn=lambda: self._validate_request_impl(state),
        )

    def _validate_request_impl(self, state: InvestigationGraphState) -> dict[str, object]:
        """Internal implementation of request validation stage."""
        t0 = time.monotonic()
        raw_question = state.get("question", "")
        clean_question = sanitize_untrusted_text(" ".join(raw_question.split()))
        if not clean_question:
            raise InvestigationExecutionError(
                "invalid_question",
                "Investigation question must not be empty.",
                retryable=False,
            )
        step = AgentStepRecord(
            step_order=0,
            agent_name="request_validator",
            iteration_number=0,
            status="completed",
            summary=(
                f"Validated scope project={self._scope.project_id} "
                f"source_scope={self._scope.source_scope}"
            ),
            duration_ms=_elapsed_ms(t0),
        )
        return {
            "question": clean_question,
            "scope": self._scope,
            "bounds": self._bounds,
            "started_monotonic": state.get("started_monotonic", time.monotonic()),
            "step_counter": 1,
            "research_iterations": 0,
            "retrieval_calls_used": 0,
            "executed_queries": [],
            "pending_queries": [],
            "pinned_snapshot_id": self._scope.snapshot_id,
            "pinned_commit_sha": None,
            "warnings": [],
            "agent_steps": [step],
            "retrieval_traces": [],
            "total_prompt_tokens": 0,
            "total_completion_tokens": 0,
            "llm_call_count": 0,
            "status": "completed",
        }

    def planner_node(self, state: InvestigationGraphState) -> dict[str, object]:
        """Decompose investigation question into bounded retrieval sub-queries."""
        return self._run_stage(
            agent_name="planner",
            iteration_number=0,
            start_message="Planning investigation strategy and bounded search queries.",
            fn=lambda: self._planner_impl(state),
        )

    def _planner_impl(self, state: InvestigationGraphState) -> dict[str, object]:
        """Internal implementation of planner stage."""
        self._check_deadline(state, "planner")
        step_idx = state.get("step_counter", 1)
        scope = self._scope
        user_prompt = (
            f"INVESTIGATION QUESTION:\n{state['question']}\n\n"
            f"IMMUTABLE SCOPE:\n"
            f"- source_scope: {scope.source_scope}\n"
            f"- repository_filter_active: {scope.repository_id is not None}\n"
            f"- historical_snapshot_pinned: {scope.snapshot_id is not None}\n"
            f"- max_search_queries: {self._bounds.max_planner_queries}\n\n"
            "Generate focused search queries to investigate the question accurately."
        )
        out, meta = self._call_llm_bounded(
            agent_name="planner",
            step_order=step_idx,
            system_prompt=PLANNER_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema=PlannerOutput,
        )
        assert isinstance(out, PlannerOutput)
        bounded_queries = list(out.search_queries[: self._bounds.max_planner_queries])
        # Lock source_scope if caller pinned "code" or "docs"
        normalized_queries = [
            q.model_copy(
                update={
                    "source_scope": scope.source_scope
                    if scope.source_scope != "all"
                    else q.source_scope
                }
            )
            for q in bounded_queries
        ]
        bounded_plan = out.model_copy(update={"search_queries": normalized_queries})

        step = AgentStepRecord(
            step_order=step_idx,
            agent_name="planner",
            iteration_number=0,
            status="completed",
            summary=f"Planned {len(normalized_queries)} bounded search queries.",
            prompt_tokens=meta.prompt_tokens,
            completion_tokens=meta.completion_tokens,
            duration_ms=meta.duration_ms,
        )
        return {
            "plan": bounded_plan,
            "pending_queries": normalized_queries,
            "step_counter": step_idx + 1,
            "agent_steps": [*state.get("agent_steps", []), step],
            "total_prompt_tokens": state.get("total_prompt_tokens", 0) + meta.prompt_tokens,
            "total_completion_tokens": (
                state.get("total_completion_tokens", 0) + meta.completion_tokens
            ),
            "llm_call_count": state.get("llm_call_count", 0) + 1,
        }

    def researcher_node(self, state: InvestigationGraphState) -> dict[str, object]:
        """Execute bounded queries via OpsPilot Hybrid RetrievalService."""
        next_iter = state.get("research_iterations", 0) + 1
        return self._run_stage(
            agent_name="researcher",
            iteration_number=next_iter,
            start_message=(
                f"Retrieving hybrid code, lexical, and OSKE evidence (pass {next_iter})."
            ),
            fn=lambda: self._researcher_impl(state),
        )

    def _researcher_impl(self, state: InvestigationGraphState) -> dict[str, object]:
        """Internal implementation of evidence researcher stage."""
        self._check_deadline(state, "researcher")
        step_idx = state.get("step_counter", 2)
        iteration = state.get("research_iterations", 0) + 1
        t0 = time.monotonic()

        calls_used = state.get("retrieval_calls_used", 0)
        remaining_budget = max(0, self._bounds.max_retrieval_calls - calls_used)
        executed = list(state.get("executed_queries", []))
        executed_lower = {q.strip().lower() for q in executed}
        traces = list(state.get("retrieval_traces", []))
        warnings = list(state.get("warnings", []))

        pinned_snapshot_id = state.get("pinned_snapshot_id", self._scope.snapshot_id)
        pinned_commit_sha = state.get("pinned_commit_sha")

        new_items_added = 0
        ran_calls = 0

        for planned in state.get("pending_queries", []):
            if ran_calls >= remaining_budget:
                warnings.append(
                    f"Reached max_retrieval_calls={self._bounds.max_retrieval_calls}; "
                    "skipping remaining queries."
                )
                break
            norm_q = " ".join(planned.query.split())
            if not norm_q or norm_q.lower() in executed_lower:
                continue

            executed.append(norm_q)
            executed_lower.add(norm_q.lower())
            ran_calls += 1

            eff_scope = (
                self._scope.source_scope
                if self._scope.source_scope != "all"
                else planned.source_scope
            )
            eff_snapshot_id = pinned_snapshot_id if self._scope.repository_id is not None else None

            try:
                result = self._retrieval.search_project_knowledge(
                    self._organization,
                    self._scope.project_id,
                    query=norm_q,
                    limit=min(8, self._bounds.max_evidence_items),
                    repository_id=self._scope.repository_id,
                    snapshot_id=eff_snapshot_id,
                    source_scope=eff_scope,
                    language=planned.language,
                    path_prefix=planned.path_prefix,
                )
            except RetrievalSnapshotIncompleteError as exc:
                raise InvestigationExecutionError(
                    "snapshot_incomplete",
                    str(exc),
                    retryable=False,
                ) from exc
            except RetrievalAllLanesFailedError as exc:
                warnings.append(f"All retrieval lanes failed for query '{norm_q}': {exc}")
                traces.append(
                    RetrievalTraceRecord(
                        query=norm_q,
                        iteration_number=iteration,
                        result_count=0,
                        elapsed_ms=0,
                        lane_statuses={"all": "unavailable"},
                        warnings=[str(exc)],
                    )
                )
                if not self._catalog.items and ran_calls >= 1 and remaining_budget <= 1:
                    raise InvestigationExecutionError(
                        "retrieval_unavailable",
                        str(exc),
                        retryable=True,
                    ) from exc
                continue
            except RetrievalError as exc:
                raise InvestigationExecutionError(
                    "retrieval_error",
                    str(exc),
                    retryable=False,
                ) from exc

            # Pin snapshot across subsequent calls when repository_id is targeted
            if (
                self._scope.repository_id is not None
                and pinned_snapshot_id is None
                and len(result.scope.selected_snapshots) == 1
            ):
                snap = result.scope.selected_snapshots[0]
                pinned_snapshot_id = snap.snapshot_id
                pinned_commit_sha = snap.commit_sha
            elif pinned_commit_sha is None and len(result.scope.selected_snapshots) == 1:
                pinned_commit_sha = result.scope.selected_snapshots[0].commit_sha

            added = self._catalog.add_retrieved(result.evidence)
            new_items_added += len(added)
            for w in result.warnings:
                if w not in warnings:
                    warnings.append(w)

            traces.append(
                RetrievalTraceRecord(
                    query=norm_q,
                    iteration_number=iteration,
                    result_count=len(result.evidence),
                    elapsed_ms=result.elapsed_ms,
                    lane_statuses={lr.lane: lr.status for lr in result.lane_results},
                    warnings=list(result.warnings),
                )
            )

        for cw in self._catalog.warnings:
            if cw not in warnings:
                warnings.append(cw)

        step_status = "completed" if ran_calls > 0 or self._catalog.items else "partial"
        step = AgentStepRecord(
            step_order=step_idx,
            agent_name="researcher",
            iteration_number=iteration,
            status=step_status,
            summary=(
                f"Executed {ran_calls} retrieval call(s); added {new_items_added} new "
                f"evidence item(s) (catalog size={len(self._catalog.items)})."
            ),
            tool_calls_count=ran_calls,
            duration_ms=_elapsed_ms(t0),
            warnings=warnings[-5:] if warnings else [],
        )
        return {
            "research_iterations": iteration,
            "retrieval_calls_used": calls_used + ran_calls,
            "executed_queries": executed,
            "pending_queries": [],
            "pinned_snapshot_id": pinned_snapshot_id,
            "pinned_commit_sha": pinned_commit_sha,
            "warnings": warnings,
            "retrieval_traces": traces,
            "step_counter": step_idx + 1,
            "agent_steps": [*state.get("agent_steps", []), step],
            "status": "partial" if not self._catalog.items else state.get("status", "completed"),
        }

    def hypothesis_analyst_node(self, state: InvestigationGraphState) -> dict[str, object]:
        """Analyze retrieved evidence and separate observed facts from inferred hypotheses."""
        iteration = state.get("research_iterations", 1)
        return self._run_stage(
            agent_name="hypothesis_analyst",
            iteration_number=iteration,
            start_message=(
                f"Analyzing retrieved evidence and formulating hypotheses (pass {iteration})."
            ),
            fn=lambda: self._hypothesis_analyst_impl(state),
        )

    def _hypothesis_analyst_impl(self, state: InvestigationGraphState) -> dict[str, object]:
        """Internal implementation of hypothesis analyst stage."""
        self._check_deadline(state, "hypothesis_analyst")
        step_idx = state.get("step_counter", 3)
        iteration = state.get("research_iterations", 1)

        prior_critiques = state.get("verified_reviews_json") or []
        critique_text = (
            "\n".join(
                f"- {r.get('title')}: {r.get('support_status')} ({r.get('critique')})"
                for r in prior_critiques
            )
            if prior_critiques
            else "None (initial analysis pass)."
        )

        def _build_analyst_prompt(evidence_block: str) -> str:
            return (
                f"INVESTIGATION QUESTION:\n{state['question']}\n\n"
                f"PLANNER PROBLEM SUMMARY:\n{state['plan'].problem_summary}\n\n"
                f"PRIOR VERIFIER CRITIQUE:\n{critique_text}\n\n"
                f"RETRIEVED EVIDENCE CATALOGUE ({len(self._catalog.items)} items):\n"
                f"{evidence_block}\n\n"
                "Synthesize candidate hypotheses. Explicitly distinguish observed facts from "
                "inferences, and cite ONLY evidence_ref IDs ('E1', 'E2', ...)."
            )

        user_prompt, was_trimmed = self._fit_prompt_with_evidence(
            system_prompt=ANALYST_SYSTEM_PROMPT,
            prompt_builder=_build_analyst_prompt,
            initial_chars=self._bounds.max_context_chars,
        )
        warnings = list(state.get("warnings", []))
        if was_trimmed:
            note = "Analyst prompt context deterministically tightened to fit LLM context budget."
            if note not in warnings:
                warnings.append(note)

        out, meta = self._call_llm_bounded(
            agent_name="hypothesis_analyst",
            step_order=step_idx,
            system_prompt=ANALYST_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema=AnalystOutput,
        )
        assert isinstance(out, AnalystOutput)

        step = AgentStepRecord(
            step_order=step_idx,
            agent_name="hypothesis_analyst",
            iteration_number=iteration,
            status="completed",
            summary=f"Produced {len(out.hypotheses)} candidate hypothesis/hypotheses.",
            prompt_tokens=meta.prompt_tokens,
            completion_tokens=meta.completion_tokens,
            duration_ms=meta.duration_ms,
        )
        return {
            "analyst_output": out,
            "warnings": warnings,
            "step_counter": step_idx + 1,
            "agent_steps": [*state.get("agent_steps", []), step],
            "total_prompt_tokens": state.get("total_prompt_tokens", 0) + meta.prompt_tokens,
            "total_completion_tokens": (
                state.get("total_completion_tokens", 0) + meta.completion_tokens
            ),
            "llm_call_count": state.get("llm_call_count", 0) + 1,
        }

    def evidence_verifier_node(self, state: InvestigationGraphState) -> dict[str, object]:
        """Challenge hypotheses semantically AND apply deterministic citation validation."""
        iteration = state.get("research_iterations", 1)
        return self._run_stage(
            agent_name="evidence_verifier",
            iteration_number=iteration,
            start_message=(
                f"Verifying claims against evidence catalogue and citations (pass {iteration})."
            ),
            fn=lambda: self._evidence_verifier_impl(state),
        )

    def _evidence_verifier_impl(self, state: InvestigationGraphState) -> dict[str, object]:
        """Internal implementation of evidence verifier stage."""
        self._check_deadline(state, "evidence_verifier")
        step_idx = state.get("step_counter", 4)
        iteration = state.get("research_iterations", 1)
        warnings = list(state.get("warnings", []))

        analyst_out = state["analyst_output"]
        raw_hyp = analyst_out.model_dump_json(indent=2)
        rem_iters = max(0, self._bounds.max_research_iterations - iteration)
        rem_calls = max(0, self._bounds.max_retrieval_calls - state.get("retrieval_calls_used", 0))
        budget = self._safe_prompt_token_budget()

        hyp_cap = 3500
        user_prompt = ""
        was_trimmed = False
        for cap in (3500, 1800, 900):
            hyp_summary = (
                raw_hyp if len(raw_hyp) <= cap else raw_hyp[: cap - 20] + "\n...[truncated]"
            )
            if len(raw_hyp) > cap:
                was_trimmed = True

            def _build_verifier_prompt(evidence_block: str, hs: str = hyp_summary) -> str:
                return (
                    f"INVESTIGATION QUESTION:\n{state['question']}\n\n"
                    f"CANDIDATE HYPOTHESES JSON:\n{hs}\n\n"
                    f"RETRIEVED EVIDENCE CATALOGUE:\n{evidence_block}\n\n"
                    f"REMAINING RESEARCH BUDGET: iterations={rem_iters}, "
                    f"retrieval_calls={rem_calls}.\n"
                    "Verify every claim strictly against the evidence blocks. Set "
                    "needs_additional_research=true with follow_up_queries only if critical "
                    "gaps remain."
                )

            candidate_prompt, ev_trimmed = self._fit_prompt_with_evidence(
                system_prompt=VERIFIER_SYSTEM_PROMPT,
                prompt_builder=_build_verifier_prompt,
                initial_chars=self._bounds.max_context_chars,
            )
            est = (
                estimate_token_count(VERIFIER_SYSTEM_PROMPT)
                + estimate_token_count(candidate_prompt)
                + 64
            )
            user_prompt = candidate_prompt
            was_trimmed = was_trimmed or ev_trimmed
            hyp_cap = cap
            if est <= budget:
                break

        if was_trimmed:
            note = (
                f"Evidence verifier prompt context tightened (hyp_cap={hyp_cap}) "
                "to preserve instructions inside LLM context budget."
            )
            if note not in warnings:
                warnings.append(note)
        out, meta = self._call_llm_bounded(
            agent_name="evidence_verifier",
            step_order=step_idx,
            system_prompt=VERIFIER_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema=VerifierOutput,
        )
        assert isinstance(out, VerifierOutput)

        # Apply deterministic citation validation over verifier's verdicts immediately!
        verified_reviews_json: list[dict[str, object]] = []
        for rev in out.reviews:
            valid_cites, cite_warns = self._validator.validate_citations(
                rev.cited_evidence,
                catalog=self._catalog,
                scope=self._scope,
            )
            eff_status, status_warns = self._validator.enforce_support_classification(
                title=rev.title,
                claimed_status=rev.support_status,
                validated_citations=valid_cites,
            )
            for w in [*cite_warns, *status_warns]:
                if w not in warnings:
                    warnings.append(w)

            verified_reviews_json.append(
                {
                    "hypothesis_id": rev.hypothesis_id,
                    "title": rev.title,
                    "support_status": eff_status.value,
                    "critique": rev.critique,
                    "confidence": rev.confidence,
                    "validated_refs": [c.evidence_ref for c in valid_cites],
                }
            )

        executed_lower = {q.strip().lower() for q in state.get("executed_queries", [])}
        follow_ups = [
            q.model_copy(
                update={
                    "source_scope": self._scope.source_scope
                    if self._scope.source_scope != "all"
                    else q.source_scope
                }
            )
            for q in out.follow_up_queries
            if " ".join(q.query.split()).lower() not in executed_lower
        ]

        step = AgentStepRecord(
            step_order=step_idx,
            agent_name="evidence_verifier",
            iteration_number=iteration,
            status="completed",
            summary=(
                f"Verified {len(verified_reviews_json)} claim(s); "
                f"needs_additional_research={out.needs_additional_research and bool(follow_ups)}."
            ),
            prompt_tokens=meta.prompt_tokens,
            completion_tokens=meta.completion_tokens,
            duration_ms=meta.duration_ms,
            warnings=warnings[-5:] if warnings else [],
        )
        return {
            "verifier_output": out,
            "verified_reviews_json": verified_reviews_json,
            "pending_queries": follow_ups,
            "warnings": warnings,
            "step_counter": step_idx + 1,
            "agent_steps": [*state.get("agent_steps", []), step],
            "total_prompt_tokens": state.get("total_prompt_tokens", 0) + meta.prompt_tokens,
            "total_completion_tokens": (
                state.get("total_completion_tokens", 0) + meta.completion_tokens
            ),
            "llm_call_count": state.get("llm_call_count", 0) + 1,
        }

    def route_after_verifier(self, state: InvestigationGraphState) -> str:
        """Deterministically route to follow-up research or report composition under strict caps."""
        verifier = state.get("verifier_output")
        if verifier is None or not verifier.needs_additional_research:
            return "report_composer"
        if not state.get("pending_queries"):
            return "report_composer"
        if state.get("research_iterations", 0) >= self._bounds.max_research_iterations:
            return "report_composer"
        if state.get("retrieval_calls_used", 0) >= self._bounds.max_retrieval_calls:
            return "report_composer"
        started = state.get("started_monotonic", time.monotonic())
        if (time.monotonic() - started) >= self._bounds.max_duration_seconds:
            return "report_composer"
        return "researcher"

    def report_composer_node(self, state: InvestigationGraphState) -> dict[str, object]:
        """Compose final structured & Markdown report backed strictly by validated citations."""
        iteration = state.get("research_iterations", 1)
        return self._run_stage(
            agent_name="report_composer",
            iteration_number=iteration,
            start_message="Composing verified findings and grounded investigation report.",
            fn=lambda: self._report_composer_impl(state),
        )

    def _report_composer_impl(self, state: InvestigationGraphState) -> dict[str, object]:
        """Internal implementation of report composer stage."""
        self._check_deadline(state, "report_composer")
        step_idx = state.get("step_counter", 5)
        iteration = state.get("research_iterations", 1)
        warnings = list(state.get("warnings", []))

        verifier_out = state["verifier_output"]
        verified_summary = state.get("verified_reviews_json") or []

        def _build_composer_prompt(evidence_block: str) -> str:
            return (
                f"INVESTIGATION QUESTION:\n{state['question']}\n\n"
                f"VERIFIED CLAIMS:\n{verified_summary}\n\n"
                f"CONTRADICTIONS DETECTED:\n{verifier_out.contradictions_detected}\n\n"
                f"RETRIEVED EVIDENCE CATALOGUE:\n{evidence_block}\n\n"
                "Compose the final structured investigation report. Present verified supported "
                "findings first, preserve hypotheses/inferences distinctly, do NOT promote "
                "unsupported claims to verified conclusions, and cite only E# refs."
            )

        user_prompt, was_trimmed = self._fit_prompt_with_evidence(
            system_prompt=REPORT_COMPOSER_SYSTEM_PROMPT,
            prompt_builder=_build_composer_prompt,
            initial_chars=min(self._bounds.max_context_chars, 6000),
        )
        if was_trimmed:
            note = (
                "Report composer evidence block tightened deterministically to fit context budget."
            )
            if note not in warnings:
                warnings.append(note)
        draft, meta = self._call_llm_bounded(
            agent_name="report_composer",
            step_order=step_idx,
            system_prompt=REPORT_COMPOSER_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema=InvestigationReportDraft,
        )
        assert isinstance(draft, InvestigationReportDraft)

        validated_findings: list[ValidatedFinding] = []
        for idx, item in enumerate(draft.findings):
            valid_cites, cite_warns = self._validator.validate_citations(
                item.cited_evidence,
                catalog=self._catalog,
                scope=self._scope,
            )
            eff_status, status_warns = self._validator.enforce_support_classification(
                title=item.title,
                claimed_status=item.support_status,
                validated_citations=valid_cites,
            )
            for w in [*cite_warns, *status_warns]:
                if w not in warnings:
                    warnings.append(w)

            # Unsupported/contradicted claims cannot pretend to be verified_finding
            eff_type = item.finding_type
            if (
                eff_status
                in {
                    SupportClassification.UNSUPPORTED,
                    SupportClassification.CONTRADICTED,
                }
                and eff_type == "verified_finding"
            ):
                eff_type = "hypothesis"

            validated_findings.append(
                ValidatedFinding(
                    finding_order=idx,
                    title=item.title,
                    finding_type=eff_type,
                    support_status=eff_status,
                    severity=item.severity,
                    confidence_score=item.confidence_score,
                    statement=item.statement,
                    observed_facts=list(item.observed_facts),
                    inferred_explanations=list(item.inferred_explanations),
                    verification_notes=item.verification_notes,
                    validated_citations=valid_cites,
                )
            )

        # Deterministic ordering: supported verified findings first, then partial, then others
        rank_map = {
            SupportClassification.SUPPORTED: 0,
            SupportClassification.PARTIALLY_SUPPORTED: 1,
            SupportClassification.CONTRADICTED: 2,
            SupportClassification.UNSUPPORTED: 3,
        }
        validated_findings.sort(key=lambda f: (rank_map[f.support_status], f.finding_order))
        validated_findings = [
            f.model_copy(update={"finding_order": idx}) for idx, f in enumerate(validated_findings)
        ]

        uncertainties = list(draft.uncertainties_and_limitations)
        for contradiction in verifier_out.contradictions_detected:
            note = f"Contradiction detected: {contradiction}"
            if note not in uncertainties:
                uncertainties.append(note)
        for w in warnings:
            if w not in uncertainties:
                uncertainties.append(w)

        if not self._catalog.items and (
            "No matching evidence items were retrieved inside the selected scope."
            not in uncertainties
        ):
            uncertainties.append(
                "No matching evidence items were retrieved inside the selected scope."
            )

        final_md = render_canonical_report_markdown(
            question=state["question"],
            scope=self._scope,
            resolved_commit_sha=state.get("pinned_commit_sha"),
            executive_summary=draft.executive_summary,
            findings=validated_findings,
            uncertainties=uncertainties,
            catalog=self._catalog,
        )

        # Mark partial if empty evidence or unsupported downgrade or lane warnings occurred
        final_status = "completed"
        if not self._catalog.items or any("All retrieval lanes failed" in w for w in warnings):
            final_status = "partial"

        step = AgentStepRecord(
            step_order=step_idx,
            agent_name="report_composer",
            iteration_number=iteration,
            status="completed",
            summary=(
                f"Composed final report with {len(validated_findings)} validated finding(s) "
                f"and {len(self._catalog.items)} catalog evidence item(s)."
            ),
            prompt_tokens=meta.prompt_tokens,
            completion_tokens=meta.completion_tokens,
            duration_ms=meta.duration_ms,
        )
        return {
            "report_draft": draft,
            "validated_findings": validated_findings,
            "uncertainties": uncertainties,
            "final_report_md": final_md,
            "warnings": warnings,
            "status": final_status,
            "step_counter": step_idx + 1,
            "agent_steps": [*state.get("agent_steps", []), step],
            "total_prompt_tokens": state.get("total_prompt_tokens", 0) + meta.prompt_tokens,
            "total_completion_tokens": (
                state.get("total_completion_tokens", 0) + meta.completion_tokens
            ),
            "llm_call_count": state.get("llm_call_count", 0) + 1,
        }

    def build_outcome(self, final_state: InvestigationGraphState) -> FinalInvestigationOutcome:
        """Assemble the final validated investigation outcome from finished LangGraph state."""
        draft = final_state["report_draft"]
        total_duration_ms = _elapsed_ms(final_state.get("started_monotonic", time.monotonic()))
        exec_meta = {
            "llm_provider": self._llm.provider_name,
            "llm_model": self._llm.model_name,
            "llm_context_window": self._llm.context_window,
            "llm_calls": final_state.get("llm_call_count", 0),
            "total_prompt_tokens": final_state.get("total_prompt_tokens", 0),
            "total_completion_tokens": final_state.get("total_completion_tokens", 0),
            "research_iterations": final_state.get("research_iterations", 0),
            "retrieval_calls_used": final_state.get("retrieval_calls_used", 0),
            "catalog_size": len(self._catalog.items),
            "total_duration_ms": total_duration_ms,
        }
        status_val: str = final_state.get("status", "completed")
        typed_status = "partial" if status_val == "partial" else "completed"
        return FinalInvestigationOutcome(
            status=typed_status,
            scope=self._scope,
            resolved_snapshot_id=final_state.get("pinned_snapshot_id"),
            resolved_commit_sha=final_state.get("pinned_commit_sha"),
            plan=final_state["plan"],
            evidence_catalog=self._catalog.items,
            findings=final_state.get("validated_findings", []),
            executive_summary=draft.executive_summary,
            uncertainties_and_limitations=final_state.get("uncertainties", []),
            reasoning_summary=draft.reasoning_summary,
            final_report_md=final_state["final_report_md"],
            agent_steps=final_state.get("agent_steps", []),
            retrieval_traces=final_state.get("retrieval_traces", []),
            execution_metadata=exec_meta,
            warnings=final_state.get("warnings", []),
        )
