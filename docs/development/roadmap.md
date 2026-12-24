# OpsPilot Development Roadmap

Each milestone below delivers a **vertical slice** (backend + persistence + frontend + tests) so the UI and API evolve together without placeholder data.

> **Current Phase:** **Tasks 01–09 Completed** · **Next Phase: Task 10 — Human-in-the-Loop Action Governance**
> **Local-Model Verification Caveat:** Automated test suites verify all AI, OSKE, hybrid RAG, LangGraph, SSE, and MCP pipelines offline (`DeterministicTestEmbeddingProvider` and `FakeLLMProvider`). Real local Ollama inference (`nomic-embed-text:v1.5` and `qwen3:4b-instruct`) has not yet been executed against live model weights.

---

## Completed Milestones (Tasks 01–09)

- **Task 01 — Project Initialization** *(Completed)*: Monorepo layout, FastAPI health service, React + TypeScript + Vite shell, PostgreSQL (`pgvector`) + Redis Docker Compose, initial tests & docs.
- **Task 02 — Product Specification & Architecture Finalization** *(Completed)*: Product differentiation, MVP boundaries, conceptual database schema, AI/RAG/MCP architecture, frontend design system, security architecture, ADR-0001..0004, and development roadmap.
- **Task 03 — Database Foundation + Frontend Design System** *(Completed)*: SQLAlchemy 2 engine/session pooling, Alembic initial migration (`pgvector` + `users`, `organizations`, `memberships`, `projects` with composite-FK tenancy), and dark-first React shell (`AppShell`, `shadcn/ui`, TanStack Query, Zustand, ADR-0005).
- **Task 04 — Authentication & Secure Session Management** *(Completed)*: Argon2id registration/login/logout, atomic default organization + `owner` membership on registration, `HttpOnly` JWT access cookies, rotating SHA-256 `refresh_tokens` with multi-tab grace window & reuse detection, HMAC CSRF, Redis rate limiting, protected React routes, and silent refresh client (`ADR-0006`).
- **Task 05 — Organization, Workspace & Project Management** *(Completed)*: Organization switcher (`useWorkspaceStore`), RBAC member management (`owner`/`admin`/`member`/`viewer`), last-owner locking, exact-slug org deletion, and tenant-scoped project CRUD with strict IDOR isolation.
- **Task 06 — GitHub Integration & Repository Explorer** *(Completed)*: Read-only GitHub App (`contents: read`, `metadata: read`), two-stage installation + OAuth/PKCE flow, AES-256-GCM encrypted Redis token cache, multi-installation discovery, project repository linking, and Repository Explorer UI (`ADR-0007`).
- **Task 07 — Repository & Documentation Ingestion** *(Completed)*: GitHub repository synchronization, secret/binary filtering, PDF/DOCX/Markdown/RST/TXT extraction, immutable `DocumentVersion` + `LocalBlobStorage`, Celery worker + PostgreSQL durable `IngestionDispatcher`, and Ingestion/Document Manager UI (`ADR-0008`).
- **Task 08 — Hybrid RAG, OSKE & Evaluation** *(Completed)*: `nomic-embed-text:v1.5` embedding abstraction (with non-truncating FastEmbed input checks), modular source/doc chunking, idempotent `document_chunks` (`VECTOR(768)` + `GIN` FTS), offline Tree-sitter OSKE parsing & cross-file resolution (`repository_snapshots`, `code_analysis_runs`, `code_entities`, `code_relationships`), `ScopeResolver` snapshot pinning, RRF hybrid retrieval, and an 18-case retrieval benchmark runner (`app/ai/evaluation/`).
- **Task 09 — Agentic Repository Investigations, Live SSE & Read-Only MCP** *(Completed)*: Bounded 6-stage LangGraph `StateGraph` (`validate_request -> planner -> researcher -> hypothesis_analyst -> evidence_verifier -> report_composer`), `EvidenceCatalog` + `DeterministicCitationValidator`, untrusted-input prompt guards, local `OllamaLLMProvider`, PostgreSQL `investigation_events` SSE stream (`Last-Event-ID` + `2.5s` polling fallback), Investigation Workspace & Evidence Explorer UI, and Read-Only STDIO MCP Server (`python -m app.mcp.server`, `mcp_tokens`).

---

## Current Next Phase: Task 10 — Human-in-the-Loop Action Governance

- [ ] Propose structured external write actions (`approval_requests`) from verified investigation findings without executing writes autonomously.
- [ ] Enforce tenant/project/investigation composite foreign keys, payload immutability (`payload_sha256` / payload snapshot), strict RBAC + CSRF, and idempotent state locking.
- [ ] Implement append-only `action_logs` auditing every approval decision, rejection, execution attempt, and external reference.
- [ ] Add explicit human-approved GitHub write adapters (validating required installation write scopes vs existing read-only GitHub App installations).
- [ ] Replace the static `ApprovalsPage` shell with a live Approval Centre queue, diff/payload preview, linked `[E#]` evidence inspection, and explicit approve/reject controls.

---

## Live Validation & Deferred Post-MVP Roadmap

### Live Local Model Validation *(Operational Milestone)*
- [ ] Install Ollama locally and pull `nomic-embed-text:v1.5` and `qwen3:4b-instruct`.
- [ ] Benchmark live indexing, hybrid retrieval quality, and real-repo multi-agent investigations without deterministic/fake test doubles.

### Genuinely Deferred Capabilities
- **Cross-Commit Diffing & Automated Replay**: Automated side-by-side behavioral comparison across commits (`commit A vs commit B`), extending existing manual historical `snapshot_id` pinning.
- **Observability & Evaluation Persistence**: Persisted `evaluation_results`, `tool_executions` telemetry table, `conversations` threading, `Recharts` evaluation dashboards, and optional `Langfuse` tracing.
- **HTTP MCP Transport**: Authenticated streamable HTTP MCP transport with OAuth 2.1 (beyond current local STDIO server).
- **Ingestion Extensions**: Optional OCR for scanned/image-only PDFs, GitHub webhook auto-sync, and cloud object storage backend (S3/R2).
- **External Integrations**: Production APM/logs (Sentry, Datadog, OpenTelemetry), Slack, Jira/Linear, and PagerDuty connectors.
