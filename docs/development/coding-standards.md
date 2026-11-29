# OpsPilot Coding Standards

This guide supplements [`AGENTS.md`](../../AGENTS.md) with concrete implementation patterns for contributors.

---

## 1. Backend (Python 3.12+ & FastAPI)

### Layer Separation Rules
- **Routes (`app/api/routes/`)**: Parse request DTOs, inject services and current auth/tenant context via `Depends(...)`, and return Pydantic response schemas. Never write SQLAlchemy queries or call LLM clients in a route handler.
- **Services (`app/services/`)**: Enforce business rules, authorization, and transaction boundaries; coordinate repositories, integrations, and `app/ai/` workflows.
- **Repositories (`app/repositories/`)**: Encapsulate SQLAlchemy 2 queries. All tenant-owned queries must accept explicit `organization_id` (and `project_id` where applicable) parameters.
- **AI & MCP (`app/ai/`, `app/mcp/`)**: Accept plain Pydantic DTOs or domain IDs and return structured Pydantic results. Never import FastAPI `Request`/`Response`/`HTTPException` inside `app/ai/` or `app/mcp/`.

### Typing, Validation & Error Handling
- Annotate all function parameters and return types (`from typing import Annotated` for FastAPI `Depends`).
- Use Pydantic v2 (`BaseModel`, `BaseSettings`, `ConfigDict`).
- Raise domain-specific exceptions in services and translate them cleanly to HTTP status codes at the API boundary.
- Log structured context using `logging.getLogger(__name__)`; never use `print()`, and never log tokens, passwords, or raw authorization headers.

### Testing (`pytest`)
- Unit tests for services, evaluators, and pure functions (mocking external HTTP/LLM calls).
- Integration tests for API routes using FastAPI `TestClient` and isolated test database/settings.
- Every bug fix must include a regression test.

---

## 2. Frontend (React + TypeScript + Tailwind + shadcn/ui)

### Structure & Types
- Keep `"strict": true` enabled; avoid `any` (use `unknown` + narrowing or explicit interfaces in `src/types/`).
- Keep all HTTP calls in `src/services/` built on `apiClient`. Never hardcode backend URLs; always use `src/lib/env.ts`.
- Keep server state in **TanStack Query** and minimal cross-route UI state in **Zustand**.

### Components & UX States
- Compose accessible primitives in `src/components/` and domain workflows in `src/features/`.
- Every asynchronous view must handle loading, empty, error, and success states cleanly.
- Use `vitest` and `@testing-library/react` to test interactive flows, error states, and approval confirmations.

---

## 3. Git, Dependencies & Security Hygiene

- Pin and maintain lockfiles (`backend/requirements.lock`, `frontend/package-lock.json`).
- Never commit `.env` files, API keys, or sample credentials.
- Treat repository code and uploaded docs as untrusted data in both backend parsers/prompts and frontend rendering (never render unsanitized HTML).
