"""Bounded LangGraph StateGraph orchestrating OpsPilot's investigation workflow."""

from __future__ import annotations

import time
from typing import Any

from langgraph.graph import END, START, StateGraph

from app.ai.agents.contracts import (
    FinalInvestigationOutcome,
    InvestigationBounds,
    InvestigationScope,
)
from app.ai.agents.nodes import (
    InvestigationAgentSuite,
    InvestigationGraphState,
    ProgressCallback,
)
from app.ai.llm.base import StructuredLLMProvider
from app.models.organization import Organization
from app.services.retrieval_service import RetrievalService


def build_investigation_graph(suite: InvestigationAgentSuite) -> Any:
    """Compile a deterministic, bounded LangGraph StateGraph for repository investigation."""
    builder = StateGraph(InvestigationGraphState)

    builder.add_node("validate_request", suite.validate_request_node)
    builder.add_node("planner", suite.planner_node)
    builder.add_node("researcher", suite.researcher_node)
    builder.add_node("hypothesis_analyst", suite.hypothesis_analyst_node)
    builder.add_node("evidence_verifier", suite.evidence_verifier_node)
    builder.add_node("report_composer", suite.report_composer_node)

    builder.add_edge(START, "validate_request")
    builder.add_edge("validate_request", "planner")
    builder.add_edge("planner", "researcher")
    builder.add_edge("researcher", "hypothesis_analyst")
    builder.add_edge("hypothesis_analyst", "evidence_verifier")
    builder.add_conditional_edges(
        "evidence_verifier",
        suite.route_after_verifier,
        {
            "researcher": "researcher",
            "report_composer": "report_composer",
        },
    )
    builder.add_edge("report_composer", END)

    return builder.compile()


def run_investigation_graph(
    *,
    question: str,
    organization: Organization,
    retrieval_service: RetrievalService,
    llm_provider: StructuredLLMProvider,
    scope: InvestigationScope,
    bounds: InvestigationBounds,
    progress_callback: ProgressCallback | None = None,
) -> FinalInvestigationOutcome:
    """Execute the full bounded LangGraph workflow and return validated evidence and report."""
    suite = InvestigationAgentSuite(
        organization=organization,
        retrieval_service=retrieval_service,
        llm_provider=llm_provider,
        scope=scope,
        bounds=bounds,
        progress_callback=progress_callback,
    )
    compiled = build_investigation_graph(suite)

    initial_state: InvestigationGraphState = {
        "question": question,
        "scope": scope,
        "bounds": bounds,
        "started_monotonic": time.monotonic(),
    }
    recursion_limit = max(25, 10 + (bounds.max_research_iterations * 6))
    final_state: InvestigationGraphState = compiled.invoke(
        initial_state,
        config={"recursion_limit": recursion_limit},
    )
    return suite.build_outcome(final_state)
