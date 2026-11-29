# OpsPilot System Architecture

## 1. Architectural Style: Modular Monolith

OpsPilot is built as a **modular monolith** with a separated React SPA frontend, a FastAPI backend, Celery background workers, PostgreSQL (`pgvector`), and Redis. This keeps deployment, local development, transactions, and debugging simple while enforcing strict internal boundaries so AI orchestration, persistence, and integrations remain decoupled.

---

## 2. High-Level System Diagram

```text
+-------------------------------------------------------------------+
|                     Frontend SPA (React + TS)                     |
|  Vite | Tailwind | shadcn/ui | TanStack Query | Zustand | SSE     |
+---------------------------------+---------------------------------+
                                  |
                     HTTP/JSON + SSE (/api/v1/...)
                                  |
                                  v
+-------------------------------------------------------------------+
|                   Backend API (FastAPI / Python 3.12)             |
|                                                                   |
|  api/ (HTTP) ---> services/ (Use Cases) ---> repositories/ (SQL)  |
|                      |              |                             |
|                      v              v                             |
|               integrations/     ai/ & mcp/                        |
|               (GitHub REST)   (LangGraph, RAG, MCP)               |
+----------+----------------------+----------------------+----------+
           |                      |                      |
           v                      v                      v
+-------------------+   +-------------------+   +-------------------+
| PostgreSQL 16     |   | Redis 7           |   | Celery Workers    |
| + pgvector        |   | Broker / Cache /  |   | Indexing & Async  |
| App Data & Vectors|   | SSE Pub/Sub       |   | Investigations    |
+-------------------+   +---------+---------+   +---------+---------+
                                  ^                       |
                                  +-----------------------+
```

External systems connected from backend/workers:
- **GitHub API** (repository metadata, contents, commits, approval-gated issues/PRs)
- **LLM & Embedding Provider APIs** (structured reasoning and vector embeddings)
- **Langfuse** (LLM/agent tracing, latency, token, and cost telemetry)

---

## 3. Backend Package Boundaries & Dependency Rules

All backend code lives under `backend/app/` with unidirectional dependencies to prevent circular imports:

```text
main.py
  └── api/ ──> schemas/
        │
        ├──> services/ ──> repositories/ ──> models/ ──> db/
        │        │
        │        ├──> integrations/
        │        ├──> ai/ (agents, graphs, rag, retrieval, prompts, evaluation)
        │        └──> mcp/ (clients, servers)
        │
        └──> core/ (config, logging, security primitives)

workers/ ──> services/, ai/, integrations/, db/
```

| Module | Strict Responsibility | Must Never Contain |
| --- | --- | --- |
| `app/main.py` | `create_app()`, middleware, lifespan, router mounting | Business logic, DB queries, AI calls |
| `app/core/` | `pydantic-settings` config, logging, auth/crypto primitives | Domain workflows |
| `app/api/` | Route handlers, request validation, dependency injection, SSE endpoints | SQLAlchemy queries, LLM calls, business rules |
| `app/schemas/` | Pydantic v2 DTOs (request/response/SSE event payloads) | ORM models, persistence logic |
| `app/services/` | Application workflows, authorization checks, transaction orchestration | Raw HTTP parsing, SQL strings |
| `app/repositories/` | SQLAlchemy 2 queries scoped by tenant/project | HTTP exceptions, LLM prompts |
| `app/models/` & `app/db/` | SQLAlchemy ORM models, engine, async/sync session factories | Business workflows |
| `app/integrations/` | External HTTP adapters (GitHub) | Direct user-facing business logic |
| `app/workers/` | Celery tasks for repo/doc indexing & long-running investigations | Direct FastAPI request handling |
| `app/ai/` | LangGraph graphs, agent definitions, RAG chunking, hybrid retrieval, prompts, evals | Direct FastAPI route imports |
| `app/mcp/` | Official MCP Python SDK clients and read-only/gated tool servers | Unapproved external write execution |

---

## 4. Key Runtime Flows

### A. Repository & Documentation Indexing Flow
1. Frontend triggers repository sync or uploads documentation to FastAPI (`POST`).
2. Service validates project ownership, persists metadata (`repositories` / `documents`), and enqueues a Celery task via Redis.
3. Celery worker clones/fetches files or parses uploaded docs, splits them into chunks, generates embeddings, and stores `document_chunks` with vectors in PostgreSQL (`pgvector`).
4. Indexing status updates are persisted and surfaced to the frontend via polling or SSE.

### B. Live Investigation Execution Flow (Celery + SSE)
1. User submits an investigation query (`POST /api/v1/projects/{id}/investigations`).
2. Service creates an `investigations` record (`status=queued`), enqueues a Celery worker task, and returns the investigation ID immediately.
3. Frontend opens an **SSE** stream (`GET /api/v1/investigations/{id}/events`) backed by Redis Pub/Sub (plus DB replay for missed events).
4. Celery worker executes the LangGraph state machine, persisting `agent_runs`, `tool_executions`, `findings`, and optional `approval_requests` while publishing progress events to Redis.
5. Frontend renders live agent transitions, retrieved evidence, and final structured findings in real time.

### C. Approval-Gated External Write Flow
1. Report Agent proposes an external action (e.g., `create_github_issue`), creating a `pending` row in `approval_requests`.
2. User inspects the exact payload and supporting evidence in the Approval Centre and explicitly approves or rejects it.
3. Only after approval is recorded does the service dispatch the write via the GitHub integration/MCP execution layer and write an immutable audit entry to `action_logs`.

---

## 5. Final Technology Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | React 19, TypeScript (strict), Vite 6, Tailwind CSS 4, shadcn/ui, React Router, TanStack Query, Zustand, Lucide React, Framer Motion, Recharts |
| **Backend** | Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, Celery |
| **Data & Messaging** | PostgreSQL 16 + `pgvector`, Redis 7, Server-Sent Events (SSE) |
| **AI & Tooling** | LangGraph, LLM Provider APIs, Embedding Models, Official MCP Python SDK, Langfuse |
| **Infrastructure & CI** | Docker, Docker Compose, GitHub Actions |
