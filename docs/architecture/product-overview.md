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

### B. Bounded Multi-Agent Investigation & Read-Only MCP
OpsPilot uses **LangGraph** (`StateGraph`) to orchestrate six deterministic stages with explicit step budgets and scope locks:
1. **`validate_request`** — Normalizes the investigation question and locks tenant, project, repository, and snapshot scope.
2. **`planner`** — Decomposes the question into bounded hybrid retrieval sub-queries without inventing repository facts.
3. **`researcher`** — Queries the hybrid RAG + OSKE engine, deduplicates chunks into an immutable `EvidenceCatalog` (`E1..En`), and pins resolved `COMPLETE` snapshot revisions across iterations.
4. **`hypothesis_analyst`** — Forms root-cause hypotheses explicitly separating `observed_facts` from `inferred_explanations` referencing `E#` citations.
5. **`evidence_verifier`** — Challenges claims (`supported`, `partially_supported`, `unsupported`, `contradicted`) and triggers bounded follow-up retrieval when critical gaps remain, backed by `DeterministicCitationValidator`.
6. **`report_composer`** — Synthesizes supported findings first and renders deterministic Markdown grounded in verified catalog metadata.

Agents do not engage in unconstrained peer-to-peer chat; orchestration flows through a deterministic LangGraph state machine. Read-only project knowledge, OSKE entities/relationships, snapshots, and completed reports are also exposed over STDIO via the official Python **MCP** SDK (`mcp_tokens`).

### C. Investigation Replay & Auditability
- Every investigation persists its plan, agent step trace (`investigation_agent_steps`), deduplicated evidence (`investigation_evidence`), findings/citations (`investigation_findings`), and sanitized lifecycle SSE log (`investigation_events`).
- **Implemented**: Historical `snapshot_id` pinning allows investigating any past `COMPLETE` `RepositorySnapshot` cleanly.
- **Post-MVP enhancement**: Automated cross-commit diff comparison (`commit A vs commit B`) to compare findings across revisions.

### D. OpsPilot Structural Knowledge Engine (OSKE) *(Implemented in Task 08)*
- Deterministic offline **Tree-sitter** AST parsing extracts structural entities (`repository`, `directory`, `file`, `module`/`package`, `class`/`interface`/`enum`, `method`/`function`, `import`) and cross-file relationships (`IMPORTS`, `CALLS`, `EXTENDS`, `IMPLEMENTS`, `REFERENCES`, `DEPENDS_ON`) with explicit resolution provenance (`statically_resolved`, `heuristically_inferred`, `ambiguous`, `unresolved`).
- Combined with `pgvector` dense search and PostgreSQL FTS via Reciprocal Rank Fusion (`RRF`).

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
4. User uploads technical documentation (Markdown, PDF, DOCX, RST, plain text).
5. OpsPilot syncs repositories, runs Tree-sitter OSKE parsing, and chunks/embeds content into PostgreSQL (`pgvector` + FTS) in background Celery workers.
6. User starts an investigation targeting a project, repository, or pinned historical `snapshot_id`.
7. `planner` decomposes the question into bounded retrieval sub-queries.
8. `researcher` gathers hybrid RAG + OSKE evidence into an immutable `EvidenceCatalog`, and `hypothesis_analyst` separates observed facts from inferred explanations.
9. `evidence_verifier` challenges claims and validates `[E#]` citations via `DeterministicCitationValidator`.
10. `report_composer` generates a structured, evidence-backed Markdown report.
11. The complete investigation, agent step trace, and SSE event log are persisted for inspection.
12. *(Task 10 — Next)* If external write actions are proposed (e.g., creating a GitHub issue or opening a PR), the user reviews and explicitly approves or rejects them before execution.

### MVP Boundaries

| Included in Core Platform (Tasks 03–10) | Explicitly Excluded from MVP |
| --- | --- |
| User auth, organizations, RBAC & projects *(Tasks 03–05)* | Production APM / log monitoring integrations |
| Read-only GitHub App + PKCE integration *(Task 06)* | Slack, Jira, Linear, PagerDuty integrations |
| Durable ingestion, PDF/DOCX/MD/RST parsing & snapshots *(Task 07)* | OCR for image-only/scanned PDFs |
| Hybrid RAG (`pgvector` + FTS) & Tree-sitter OSKE graph *(Task 08)* | Autonomous background merges or unapproved commits |
| LangGraph investigation pipeline, SSE & read-only MCP *(Task 09)* | Multi-region / microservices deployment |
| Historical `snapshot_id` investigation pinning *(Tasks 08–09)* | Automated cross-commit diff comparison (`A vs B`) |
| Approval Centre & gated GitHub write proposals *(Task 10 — Next)* | HTTP MCP OAuth 2.1 public transport |

---

## 4. Autonomy & Human-in-the-Loop Policy

- **Autonomous (Read & Analysis)**: Reading connected repository files, searching indexed chunks, reading uploaded docs, running read-only MCP inspection tools, forming hypotheses, verifying evidence, and generating reports.
- **Approval-Gated (External Writes)**: Creating GitHub issues, posting issue/PR comments, opening pull requests, or modifying repository content **always** require explicit human approval via the Approval Centre before execution.
