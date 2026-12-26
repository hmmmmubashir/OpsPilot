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

External and local runtime systems connected from backend/workers:
- **GitHub API** (GitHub App installation discovery, read-only repository metadata/trees/blobs; controlled approval-gated branch + Pull Request delivery in Task 10 Milestone 2)
- **Local Ollama Runtime** (`OllamaEmbeddingProvider` for `nomic-embed-text:v1.5` with optional `FastEmbedOnnxProvider` CPU fallback; `OllamaLLMProvider` for `qwen3:4b-instruct` — zero external paid LLM APIs)
- **Langfuse** *(Deferred Post-MVP — not currently wired)*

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
1. Frontend triggers repository sync or uploads documentation to FastAPI (`POST` with CSRF).
2. Service validates project ownership and RBAC (`owner`/`admin`/`member`), persists metadata (`repositories` / `documents` / `document_versions` / `ingestion_jobs`), and dispatches via the PostgreSQL-backed `IngestionDispatcher` to Celery.
3. Celery worker (`--pool=solo` on Windows dev) fetches repo trees/blobs via read-only GitHub App tokens or extracts uploaded PDF/DOCX/MD/RST/TXT documents, triggers OSKE Tree-sitter analysis, chunks text/code, generates `768`-dim embeddings, and stores `document_chunks` with vectors in PostgreSQL (`pgvector`).
4. Indexing status updates are persisted in `ingestion_jobs` and surfaced to the frontend via polling.

### B. Live Investigation Execution Flow (Celery + SSE)
1. User submits an investigation query (`POST /api/v1/organizations/{org_id}/projects/{project_id}/investigations`).
2. Service creates an `investigations` record (`status=queued`) and `IngestionJob(job_type=investigation)` atomically, dispatches to Celery, and returns the investigation record immediately.
3. Frontend opens an authenticated **SSE** stream (`GET /api/v1/organizations/{org_id}/projects/{project_id}/investigations/{investigation_id}/events`) backed by short-tick PostgreSQL polling of `investigation_events` with `Last-Event-ID` / `after_sequence` cursor replay and automatic frontend polling fallback (`2.5s`) if the stream drops.
4. Celery worker executes the bounded LangGraph state machine (`validate_request` -> `planner` -> `researcher` -> `hypothesis_analyst` -> `evidence_verifier` -> `report_composer`), persisting `investigation_agent_steps`, `investigation_evidence`, `investigation_findings`, and sanitized `investigation_events`.
5. Frontend renders live stage transitions, retrieved evidence citations (`[E#]`), and structured findings in real time.

### C. Action Proposal, Approval & Controlled Execution Flow *(Task 10 — Milestones 1–2)*
1. Authorized users (`owner`/`admin`/`member`) create a `DRAFT` `ActionProposal` scoped to a project repository's verified `default_branch` and anchored to the branch's **newest branch-provenanced** `RepositorySnapshot` when `COMPLETE` (`snapshot.branch_name == target_branch`, rejecting legacy `branch_name=NULL` snapshots, newer `INCOMPLETE` sync snapshots via `INCOMPLETE_NEWER`, and active `REPO_SYNC` jobs via `SYNC_INPROGRESS`), edit as needed, and submit (`DRAFT -> PENDING_APPROVAL`) under canonical `Repository -> ActionProposal -> ActionExecution -> IngestionJob -> RepositorySnapshot` row locking (shared with `REPO_SYNC` triggers, manual retries, and worker claim/recovery/finalization) to re-verify freshness and lock `canonical_payload_snapshot` / `payload_sha256`.
2. Organization `owner` or `admin` reviewers (excluding the requester under separation of duties) inspect the diffs, SHA-256 hash, snapshot branch/freshness telemetry, and evidence references in the Approval Centre, and approve or reject bound to `expected_payload_sha256` under `SELECT ... FOR UPDATE` with fail-closed branch-aware staleness and active-sync checks.
3. Completing either a `COMPLETE` or `INCOMPLETE` repository sync (or default branch drift) invalidates active non-executed proposals to `STALE`. Once `APPROVED`, an independent `owner`/`admin` requests execution (`POST .../execute`), creating a durable `action_executions` record (`QUEUED`) and `IngestionJob(job_type=action_execute)` dispatched to Celery (`execute_action_task`), which mints an uncached repo-scoped write token, executes read-only live GitHub HEAD/blob preflight checks, creates commits via Git Data API on a deterministic non-default branch, opens a Pull Request with provenance markers, verifies remote branch/commit/tree/PR state (`SUCCEEDED`), and supports cancellation at `QUEUED`, monotonic checkpointed retries under canonical `Repository -> ActionProposal -> ActionExecution -> IngestionJob` locking, `get_ref`-first branch resume past default-branch movement, and `NEEDS_RECONCILIATION` recovery at external-write boundaries.

---

## 5. Technology Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | React, TypeScript (strict), Vite, Tailwind CSS, shadcn/ui, React Router, TanStack Query, Zustand, Lucide React, Framer Motion, Recharts |
| **Backend** | Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2, psycopg 3, Alembic, Celery |
| **Data & Messaging** | PostgreSQL 16 + `pgvector` (`0.8.7`), Redis 7, PostgreSQL-backed SSE (`investigation_events`) |
| **AI & Tooling** | LangGraph, local `OllamaEmbeddingProvider` / `FastEmbedOnnxProvider` (`nomic-embed-text:v1.5`), local `OllamaLLMProvider` (`qwen3:4b-instruct`), Tree-sitter, Official Python MCP SDK (`mcp`) |
| **Infrastructure & CI** | Docker, Docker Compose *(Langfuse telemetry deferred post-MVP)* |
