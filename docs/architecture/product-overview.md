# OpsPilot Product Specification & Overview

## 1. Product Vision

**OpsPilot** is an evidence-driven, Agentic AI software repository investigation platform. It connects to GitHub repositories and uploaded technical documentation so engineering teams can investigate complex bugs, understand unfamiliar codebases, and trace root causes with verifiable proof.

Unlike generic AI codebase chatbots that produce plausible-sounding guesses, OpsPilot operates like an engineering investigation workspace: every claim must be grounded in retrieved repository and documentation evidence, challenged by an independent verification step, persisted for replay, and gated behind human approval before any external action occurs.

---

## 2. Core Product Differentiation

### A. Evidence-Driven Investigations
- Every material finding, root-cause hypothesis, or recommendation **must** link to concrete retrieved evidence:
  - Source file paths and exact line ranges.
  - Git commit SHAs / references.
  - Uploaded technical documentation passages and section metadata.
  - Retrieved repository context and tool outputs.
- **Zero fabrication policy**: Agents must never invent file paths, symbols, line numbers, commit hashes, or verification results. If evidence is insufficient, the finding must be marked unverified or inconclusive.

### B. Bounded Multi-Agent Investigation
OpsPilot uses **LangGraph** to orchestrate six specialized agents with explicit state transitions and clear responsibilities:
1. **Planner Agent** — Decomposes the user's question or bug report into a structured investigation plan.
2. **Repository Agent** — Searches and inspects indexed source code, file structures, and Git context.
3. **Documentation Agent** — Retrieves relevant architecture docs, runbooks, and uploaded specifications.
4. **Bug Investigator** — Synthesizes code and documentation evidence to form and test root-cause hypotheses.
5. **Verification Agent** — Challenges unsupported claims, checks citation validity, and flags gaps before reporting.
6. **Report Agent** — Compiles an evidence-backed investigation report and optional proposed external actions.

Agents do not engage in unconstrained peer-to-peer chat; orchestration flows through a deterministic LangGraph state machine.

### C. Investigation Replay & Auditability
- Every investigation persists its full execution trace: user prompt, plan, individual agent runs, retrieved evidence, tool executions, findings, and evaluation telemetry.
- Users can inspect any past investigation step by step.
- **Post-MVP enhancement**: Re-run or replay saved investigations against newer repository commits to verify fixes or detect regressions.

### D. Codebase Knowledge Graph *(Post-MVP)*
- Future enhancement to model structural software relationships across:
  - Classes, methods, and interfaces.
  - Services, controllers, and repositories.
  - Module and package dependencies.
- Explicitly scoped **after** the initial MVP so graph construction does not delay core retrieval and investigation delivery.

### E. Investigation Evaluation
OpsPilot tracks measurable quality and operational metrics per investigation:
- Retrieval relevance
- Citation accuracy
- Evidence coverage
- Root-cause accuracy
- Agent completion rate
- End-to-end latency
- Token usage
- Cost per investigation

---

## 3. Final MVP Scope

### End-to-End MVP Workflow
1. User registers and creates an organization workspace.
2. User creates a project within the workspace.
3. User connects a GitHub repository to the project.
4. User uploads technical documentation (Markdown, PDF, plain text, ADRs, runbooks).
5. OpsPilot indexes repository files and uploaded documents in the background.
6. User asks a codebase question or initiates a bug investigation.
7. Planner Agent produces a structured investigation plan.
8. Repository, Documentation, and Bug Investigator agents gather and correlate evidence.
9. Verification Agent challenges unsupported findings and validates citations.
10. Report Agent generates a structured, evidence-backed report.
11. The complete investigation and execution trace are persisted for inspection.
12. If actions are proposed (e.g., creating a GitHub issue or opening a PR), the user reviews and explicitly approves or rejects them before execution.

### MVP Boundaries

| Included in MVP | Explicitly Excluded from MVP |
| --- | --- |
| User auth, organizations, projects | Production APM / log monitoring integrations |
| GitHub repository integration (read + approval-gated write) | Slack, Jira, Linear, PagerDuty integrations |
| Technical document uploads & hybrid RAG | Automated codebase Knowledge Graph builder |
| 6-agent LangGraph investigation pipeline + SSE live updates | Autonomous background merges or unapproved commits |
| Investigation history, inspection & evaluation metrics | Multi-region / microservices deployment |
| Approval Centre for GitHub write proposals | Replay-against-new-commit diffing (post-MVP) |

---

## 4. Autonomy & Human-in-the-Loop Policy

- **Autonomous (Read & Analysis)**: Reading connected repository files, searching indexed chunks, reading uploaded docs, running read-only MCP inspection tools, forming hypotheses, verifying evidence, and generating reports.
- **Approval-Gated (External Writes)**: Creating GitHub issues, posting issue/PR comments, opening pull requests, or modifying repository content **always** require explicit human approval via the Approval Centre before execution.
