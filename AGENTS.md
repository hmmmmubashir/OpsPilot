# OpsPilot Engineering Rules (`AGENTS.md`)

This document defines mandatory, permanent engineering conventions for all contributors and AI coding agents working on **OpsPilot**.

---

## 1. Architecture & Layer Boundaries

OpsPilot is structured as a **modular monolith** with strict unidirectional dependencies (no circular imports) across frontend, backend, workers, and AI modules:

- **API Layer (`backend/app/api/`)**: HTTP routing, SSE endpoints, request parsing, response serialization, and dependency wiring only. Never place SQLAlchemy queries, LLM calls, or domain logic in route handlers.
- **Entry Point (`backend/app/main.py`)**: Application factory (`create_app`), middleware registration, lifespan hooks, and router mounting only. No business logic.
- **Schemas (`backend/app/schemas/`)**: Pydantic v2 request/response/event DTOs and validation models.
- **Services (`backend/app/services/`)**: Business workflows, authorization checks, and transaction orchestration.
- **Repositories (`backend/app/repositories/`)**: Database persistence queries (SQLAlchemy 2) strictly scoped by `organization_id` / `project_id`.
- **Models (`backend/app/models/`) & DB (`backend/app/db/`)**: ORM models, engine, and session management.
- **Integrations (`backend/app/integrations/`)**: External HTTP adapters (MVP: GitHub only).
- **Workers (`backend/app/workers/`)**: Celery asynchronous background tasks (indexing and investigations).
- **AI Subsystem (`backend/app/ai/`)**: All LangGraph workflows, specialized agents, RAG ingestion, hybrid retrieval, prompts, and evaluations must stay isolated under `app/ai/` and communicate via typed Pydantic contracts.
- **MCP Subsystem (`backend/app/mcp/`)**: Official MCP Python SDK clients and servers stay isolated under `app/mcp/`.

---

## 2. AI Integrity, Autonomy & Security Rules

- **Evidence-Driven Only**: Every investigation finding must cite real retrieved evidence (file paths, line ranges, commit refs, or documentation passages). Never fabricate evidence or mark a hypothesis verified without supporting proof.
- **Bounded Multi-Agent Flow**: Coordinate specialized agents deterministically through LangGraph; avoid unconstrained peer-to-peer agent loops.
- **Human Approval Gate**: Autonomous agents may read, retrieve, analyze, verify, and propose actions. Every external write action (GitHub issues, PRs, comments, repo edits) **must** pass through an explicit human approval request before execution.
- **Untrusted Input & Prompt-Injection Defense**: Treat all repository files, commit metadata, and uploaded documentation strictly as untrusted input. Isolate system instructions from retrieved context and enforce least-privilege read-only tools inside investigation graphs.
- **Tenant Isolation & Secret Hygiene**: Scope every database and vector retrieval query by tenant (`organization_id`, `project_id`). Never hardcode credentials, and never expose secrets in logs, SSE streams, API errors, or frontend responses.

---

## 3. Coding Standards

### Python (Backend)
- Target **Python 3.12+**.
- Use explicit type hints across all functions, methods, and return values.
- Use Pydantic v2 (`BaseModel`, `BaseSettings`) for validation and environment config.
- Use structured logging via `logging` (never `print` for runtime diagnostics).
- Keep dependencies minimal, pinned via lockfiles, and scoped to the current task.

### TypeScript / React (Frontend)
- Strict TypeScript (`"strict": true`, no `any` without justification).
- Build frontend workflows incrementally alongside backend features—never defer UI integration to the end.
- Keep HTTP communication inside `src/services/` using the typed `apiClient`, server state in TanStack Query, and minimal UI state in Zustand.
- Read environment configuration from `src/lib/env.ts`.
- Build reusable UI primitives (`shadcn/ui`) in `src/components/` and domain modules in `src/features/`.
- Implement real backend integration with explicit loading, empty, error, and success states—never use fabricated live activity or hardcoded demo data in completed features.

---

## 4. Scope & Quality Discipline

- Implement only the requested task scope; do not build speculative future-phase features (e.g., Knowledge Graph, Slack/Jira/APM integrations) during MVP tasks.
- Document major architectural decisions as ADRs under `docs/decisions/`.
- Write meaningful unit and integration tests for every new endpoint, service, or UI workflow.
- Never silently ignore failing tests or claim verification without actually running the commands.

For detailed patterns, see [`docs/development/coding-standards.md`](docs/development/coding-standards.md).
