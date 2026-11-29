# ADR-0002: Bounded LangGraph Multi-Agent Orchestration & MCP Tool Isolation

- **Status**: Accepted
- **Date**: 2026-11-25

## Context

OpsPilot needs coordinated specialized reasoning across source code, documentation, hypothesis testing, citation verification, and report generation. Unconstrained autonomous agent loops ("chatting swarms") are non-deterministic, expensive, hard to replay, and prone to unsupported claims or unsafe tool invocation.

## Decision

1. **Deterministic LangGraph `StateGraph` with 6 Specialized Agents**:
   - Coordinate **Planner**, **Repository**, **Documentation**, **Bug Investigator**, **Verification**, and **Report** agents through a typed `InvestigationState` with explicit transition rules and loop budgets.
   - Require a dedicated **Verification Agent** node before final report generation to challenge unsupported findings and validate file/line citations.
2. **Tool Standardization via Official MCP Python SDK (`app/mcp/`)**:
   - Isolate external repository/tool integrations behind MCP interfaces.
   - Grant autonomous agents **read-only** tools only.
3. **Approval-Gated External Writes**:
   - External write actions (creating GitHub issues, opening PRs, commenting) may only be emitted as structured `approval_requests` and executed after explicit human approval.

## Consequences

- **Positive**: Predictable execution paths, step-level persistence for investigation replay (`agent_runs`, `tool_executions`), strong protection against prompt-injected write execution.
- **Negative**: Adding a new agent role requires explicit graph edge and state schema design rather than ad-hoc prompt wiring.
