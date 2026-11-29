# OpsPilot Development Roadmap

Each milestone below delivers a **vertical slice** (backend + persistence + frontend + tests) so the UI and API evolve together without placeholder data.

---

## Completed Foundation

- **Task 01 — Project Initialization** *(Done)*: Directory structure, FastAPI health service, React + TypeScript + Vite shell, PostgreSQL (`pgvector`) + Redis Docker Compose, initial tests & docs.
- **Task 02 — Product Specification & Architecture Finalization** *(Done)*: Finalized product differentiation, MVP boundaries, conceptual database schema (16 entities), AI/RAG/MCP architecture, frontend design system, security architecture, ADRs, and development roadmap.
- **Task 03 — Database Foundation + Frontend Design System** *(Done)*: SQLAlchemy 2 engine/session pooling, Alembic initial migration (`pgvector` + `users`, `organizations`, `memberships`, `projects` with composite-FK tenancy constraint), PostgreSQL model tests, and dark-first React design system shell (`AppShell`, `shadcn/ui` primitives, TanStack Query, Zustand, 7 structural pages + 404).
- **Task 04 — Authentication & Secure Session Management** *(Done)*: Argon2id password hashing, atomic registration (`User` + default `Organization` + `owner` `Membership`), HttpOnly cookie JWT access + rotating refresh tokens with multi-tab grace window & reuse detection, HMAC CSRF protection, Redis rate limiting, React login/register pages, protected routes, and silent refresh client.

---

## MVP Milestones

### Phase 1 — Database Layer, Migrations & Design System Shell *(Completed in Task 03)*
- **Backend**: SQLAlchemy 2 engine/session (`app/db/`), Alembic migrations (`backend/migrations/`), and core ORM models for `users`, `organizations`, `memberships`, `projects`.
- **Frontend**: `shadcn/ui` primitives, Lucide icons, Framer Motion, TanStack Query provider, Zustand UI store, and base application shell with all 7 structural pages and explicit empty states.

### Phase 2 — Authentication & Secure Sessions *(Completed in Task 04)* / Organizations & Projects *(Next)*
- **Completed (Task 04)**: Registration (with default organization + `owner` membership), login, logout, Argon2id hashing, short-lived JWT access cookies, rotating `refresh_tokens` with reuse detection & concurrent grace window, HMAC CSRF, Redis rate limiting, React `/login` & `/register`, `ProtectedRoute`, and silent refresh client.
- **Remaining**: Organization switcher, `memberships` management, and `projects` CRUD APIs + UI.

### Phase 3 — GitHub Integration & Documentation Uploads
- **Backend**: Encrypted `integrations` storage, GitHub REST integration (`app/integrations/`), `repositories` linking, `documents` upload API (Markdown/PDF/text), and Celery + Redis worker setup (`app/workers/`).
- **Frontend**: Integrations screen (GitHub connection), Repository Explorer (connect repos, upload docs, real indexing/sync status polling).

### Phase 4 — Indexing Pipeline & Hybrid RAG Retrieval
- **Backend**: Repository file & doc parsers/chunkers (`app/ai/rag/`), embedding generation, `document_chunks` storage in `pgvector` + `tsvector`, and tenant-scoped hybrid search (`app/ai/retrieval/`).
- **Frontend**: Indexed document/chunk status visibility and retrieval search preview inside Repository Explorer.

### Phase 5 — Multi-Agent LangGraph Investigation & Live SSE Workspace
- **Backend**: LangGraph 6-agent `StateGraph` (`Planner`, `Repository`, `Documentation`, `Bug Investigator`, `Verification`, `Report`), read-only MCP tool servers/clients (`app/mcp/`), persistence of `conversations`, `investigations`, `agent_runs`, `findings`, `tool_executions`, and Redis-backed SSE streaming.
- **Frontend**: **Investigation Workspace** (live SSE progress, findings + clickable code/doc evidence inspector), **Agent Execution Visualizer**, and **Investigation History** (step-by-step inspection).

### Phase 6 — Approval Centre & GitHub Write Execution
- **Backend**: `approval_requests` workflow, authorization checks, idempotent GitHub write execution (issues/PRs/comments), and immutable `action_logs` audit trail.
- **Frontend**: **Approval Centre** queue with payload/diff previews, linked evidence, explicit approve/reject modals, and execution audit history.

### Phase 7 — Evaluation, Langfuse Observability & CI Hardening
- **Backend**: Langfuse trace/span instrumentation, automated evaluators (`app/ai/evaluation/`), `evaluation_results` persistence (citation accuracy, evidence coverage, retrieval relevance, latency, tokens, cost), and GitHub Actions CI pipeline.
- **Frontend**: Evaluation & telemetry charts (`Recharts`) in Overview Dashboard and Investigation Workspace.

---

## Post-MVP Roadmap *(Explicitly Deferred)*

1. **Codebase Knowledge Graph**: AST/symbol relationship extraction across classes, methods, interfaces, services, controllers, repositories, and dependencies.
2. **Investigation Replay Against New Commits**: Re-run saved investigations against newer repository SHAs and diff findings.
3. **Additional Integrations**: Production APM/logs, Slack, Jira/Linear once core GitHub + Docs loop is proven.
