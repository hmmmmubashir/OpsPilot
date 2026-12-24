# OpsPilot

**OpsPilot** is an evidence-driven, Agentic AI software repository investigation platform built as a modular monolith with FastAPI, React + TypeScript, LangGraph, the official Python MCP SDK, PostgreSQL (`pgvector`), Redis, and Celery.

> **Current Development Status (Tasks 01–09 Complete · Next: Task 10 — Human-in-the-Loop Action Governance)**
> Core multi-tenant SaaS infrastructure, GitHub App repository integration, durable ingestion and extraction pipelines, Hybrid RAG + Tree-sitter OSKE structural indexing, bounded multi-agent LangGraph investigations with SSE streaming, and a read-only STDIO MCP server are implemented and covered by offline automated suites.
> **Live Local-Model Validation Note:** Real local Ollama model weights (`nomic-embed-text:v1.5` and `qwen3:4b-instruct`) have **not** yet been pulled or verified against a running Ollama daemon. All automated CI/local tests verify embeddings and LangGraph synthesis offline using `DeterministicTestEmbeddingProvider` and `FakeLLMProvider`, while production configuration rejects silent fake fallbacks when Ollama is unavailable.

---

## Product Purpose & Core Differentiators

OpsPilot helps engineering teams investigate bugs, architecture behavior, and cross-file dependencies across connected GitHub repositories and uploaded technical documentation without fabricating file paths or executing unapproved external writes.

- **Evidence-Grounded Multi-Agent Investigations**: Bounded LangGraph `StateGraph` (`validate_request -> planner -> researcher -> hypothesis_analyst -> evidence_verifier -> report_composer`) emits symbolic `[E#]` citations validated deterministically against run-scoped evidence metadata (`DeterministicCitationValidator`), separating observed facts from inferred explanations.
- **Hybrid RAG + OpsPilot Structural Knowledge Engine (OSKE)**: Fuses `pgvector` dense semantic search (`VECTOR(768)`), PostgreSQL `tsvector` lexical search, and Tree-sitter AST entity/relationship traversal (`CodeEntity` / `CodeRelationship`) via Reciprocal Rank Fusion (`RRF`).
- **Commit-Pinned Historical Reproducibility**: Every repository synchronization records an immutable `RepositorySnapshot` manifest (`repository_snapshots`, `repository_snapshot_files`) pinning exact `DocumentVersion` records per commit so investigations can target latest `complete` snapshots or replay specific historical revisions safely.
- **Tenant Isolation & Human-Gated Security**: Strict composite foreign keys enforce `(organization_id, project_id)` boundaries; GitHub integration uses least-privilege read-only App installation permissions (`contents: read`, `metadata: read`) and two-stage OAuth + PKCE; external write actions remain gated pending **Task 10**.

---

## Technology Stack

| Layer | Technologies |
|---|---|
| **Backend API & Domain** | Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2, psycopg 3, Alembic |
| **Database & Search** | PostgreSQL 16 + `pgvector` (`0.8.7`), HNSW cosine index + PostgreSQL `GIN` FTS |
| **Async Workers & Cache** | Celery 5, Redis 7 (`broker`, encrypted GitHub token cache, rate limits), PostgreSQL durable `IngestionDispatcher` |
| **AI, Parsing & Protocol** | LangGraph, `OllamaEmbeddingProvider` / `FastEmbedOnnxProvider` (`nomic-embed-text:v1.5`), `OllamaLLMProvider` (`qwen3:4b-instruct`), Tree-sitter (`Python`, `Java`, `JS`, `TS`, `TSX`), Official Python MCP SDK (`mcp`) |
| **Document Parsing** | `pypdf`, `python-docx`, Markdown / RST / source-code chunkers, heuristic secret scanner |
| **Frontend Workspace** | React, TypeScript (strict), Vite, Tailwind CSS, `shadcn/ui`, TanStack Query, Zustand, Lucide React, Framer Motion |

---

## Implemented Capabilities vs. Planned / Unverified

### Implemented (Tasks 01–09)
- **Auth & RBAC (Tasks 03–05)**: Argon2id registration/login/logout, `HttpOnly` JWT access cookies, rotating SHA-256 `refresh_tokens` with multi-tab grace window & reuse detection, HMAC CSRF protection, Redis rate limiting, organizations, member management (`owner`, `admin`, `member`, `viewer`), and tenant-scoped projects.
- **GitHub Integration & Ingestion (Tasks 06–07)**: GitHub App two-stage installation + OAuth/PKCE flow, AES-256-GCM encrypted Redis token cache, repository discovery/linking, durable Celery + PostgreSQL dispatcher sync, secret scanning, and async extraction for PDF, DOCX, Markdown, TXT, and RST uploads.
- **Hybrid RAG, OSKE & Evaluation (Task 08)**: Modular source/doc chunking, idempotent `document_chunks` indexing (`VECTOR(768)`), offline Tree-sitter OSKE parsing & cross-file resolution (`IMPORTS`, `CALLS`, `EXTENDS`, `IMPLEMENTS`, `REFERENCES`, `DEPENDS_ON`), `ScopeResolver` snapshot pinning, RRF hybrid retrieval, and an 18-case benchmark evaluation suite (`app/ai/evaluation/`).
- **Investigations, SSE Workspace & MCP (Task 09)**: Asynchronous LangGraph investigations with PostgreSQL persistence, live SSE progress streaming (`Last-Event-ID` replay + polling fallback), Investigation Workspace & Evidence Explorer UI, and read-only STDIO MCP server (`python -m app.mcp.server`) authenticated via project-scoped `mcp_tokens`.

### Pending Next Phase & Live Model Validation
- **Task 10 (Next)**: Human-in-the-loop `approval_requests`, `action_logs`, Approval Centre UI, and explicit human-approved GitHub write execution.
- **Live Local Model Validation**: Installing Ollama locally and validating `nomic-embed-text:v1.5` embeddings, `qwen3:4b-instruct` structured JSON inference, and end-to-end retrieval/investigation quality against live weights.
- **Deferred Post-MVP**: Langfuse tracing, cross-commit diff comparisons, HTTP MCP OAuth 2.1 transport, OCR for scanned PDFs, and external APM/Slack/Jira/Linear integrations.

## 1. Required Software

- **Python**: 3.12+ (verified on `3.12.10`)
- **Node.js**: 20+ / 24+ (verified on `v24.16.0`) and **npm** (`11.x`)
- **Docker Desktop** (with Docker Engine & Docker Compose)
- **Git**

---

## 2. Environment Configuration

1. Copy the root environment template and adjust local values if needed:

   ```powershell
   Copy-Item .env.example .env
   ```

2. Copy the frontend environment template:

   ```powershell
   Copy-Item frontend\.env.example frontend\.env
   ```

Never commit `.env` or `frontend/.env` to Git; both are excluded in `.gitignore`.

---

## 3. Infrastructure (PostgreSQL + pgvector & Redis)

Start PostgreSQL (`pgvector/pgvector:pg16`) and Redis (`redis:7-alpine`):

```powershell
docker compose up -d
```

*(If your shell uses the standalone Compose binary, run `docker-compose up -d`.)*

Check container health:

```powershell
docker compose ps
```

Verify the `vector` extension in PostgreSQL:

```powershell
docker compose exec postgres psql -U opspilot -d opspilot -c "SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';"
```

Stop containers (preserving volumes):

```powershell
docker compose down
```

Stop containers and remove persisted database/Redis volumes:

```powershell
docker compose down -v
```

---

## 4. Backend Setup & Run (`backend/`)

Create and activate a virtual environment, then install dependencies:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

*(For exact reproducible installs, use `pip install -r requirements.lock`.)*

Start the FastAPI development server:

```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Start the background Celery ingestion/investigation worker and durable PostgreSQL dispatcher (native Windows `--pool=solo` mode):

```powershell
# Terminal 2 (inside backend/.venv)
celery -A app.workers.celery_app worker --loglevel=info --pool=solo

# Terminal 3 (optional standalone durable outbox dispatcher loop)
python -m app.workers.dispatcher
```

*(Or run the containerized worker service via `docker compose up -d`.)*

*(Optional)* Start OpsPilot's read-only STDIO MCP server after minting a personal project-scoped token (`opmcp_...`) in the Project UI:

```powershell
$env:OPSPILOT_MCP_TOKEN = "opmcp_your_project_token_here"
python -m app.mcp.server
```

Health endpoints:
- `GET http://127.0.0.1:8000/health`
- `GET http://127.0.0.1:8000/api/v1/health`

Run backend tests, linter, and schema checks (from `backend/` with PostgreSQL + Redis running):

```powershell
pytest tests -v
ruff check app tests
alembic check
```

Run Alembic database migrations (from `backend/`):

```powershell
alembic upgrade head
alembic current
```

Create a new migration after model changes:

```powershell
alembic revision --autogenerate -m "describe_change"
```

---

## 5. Frontend Setup & Run (`frontend/`)

Install dependencies:

```powershell
cd frontend
npm install
```

*(On Windows with restricted PowerShell `.ps1` script execution, use `npm.cmd` instead of `npm`.)*

Start the Vite development server (`http://127.0.0.1:5173`):

```powershell
npm run dev
```

> **Local Cookie Note:** Keep both frontend (`http://127.0.0.1:5173`) and backend (`http://127.0.0.1:8000`) on `127.0.0.1` (matching `.env` and `frontend/.env`) so `SameSite=Lax` `HttpOnly` cookies and CSRF headers work cleanly across ports.

Run frontend tests (`Vitest`), TypeScript check, and production build (`Vite`):

```powershell
npm.cmd test
npm.cmd run build
```

---

## 6. Project Structure & Documentation

### Engineering & Development
- Permanent engineering rules: [AGENTS.md](AGENTS.md)
- Coding standards: [docs/development/coding-standards.md](docs/development/coding-standards.md)
- Development roadmap: [docs/development/roadmap.md](docs/development/roadmap.md)

### Architecture Specifications & Evaluation
- Architecture index: [docs/architecture/overview.md](docs/architecture/overview.md)
- Product specification & MVP scope: [docs/architecture/product-overview.md](docs/architecture/product-overview.md)
- System architecture: [docs/architecture/system-architecture.md](docs/architecture/system-architecture.md)
- AI, LangGraph, RAG, OSKE & Investigations architecture: [docs/architecture/ai-architecture.md](docs/architecture/ai-architecture.md)
- Ingestion, versioning & worker architecture: [docs/architecture/ingestion-and-workers.md](docs/architecture/ingestion-and-workers.md)
- Read-only MCP STDIO integration: [docs/architecture/mcp-integration.md](docs/architecture/mcp-integration.md)
- Frontend architecture & design system: [docs/architecture/frontend-architecture.md](docs/architecture/frontend-architecture.md)
- Database design & implementation status: [docs/architecture/database-design.md](docs/architecture/database-design.md)
- Security architecture: [docs/architecture/security-architecture.md](docs/architecture/security-architecture.md)
- Retrieval benchmark report (offline baseline): [docs/evaluation/retrieval-benchmark-report.md](docs/evaluation/retrieval-benchmark-report.md)

### Architecture Decision Records (ADRs)
- ADR-0001 (Foundation & modular monolith): [docs/decisions/0001-modular-monolith-foundation.md](docs/decisions/0001-modular-monolith-foundation.md)
- ADR-0002 (LangGraph & MCP tool isolation): [docs/decisions/0002-langgraph-multi-agent-and-mcp.md](docs/decisions/0002-langgraph-multi-agent-and-mcp.md)
- ADR-0003 (pgvector hybrid RAG, Celery & SSE): [docs/decisions/0003-pgvector-hybrid-rag-and-celery-sse.md](docs/decisions/0003-pgvector-hybrid-rag-and-celery-sse.md)
- ADR-0004 (Frontend design system & co-development): [docs/decisions/0004-frontend-design-system-and-state-stack.md](docs/decisions/0004-frontend-design-system-and-state-stack.md)
- ADR-0005 (Database foundation & composite-FK tenancy): [docs/decisions/0005-database-foundation-and-migrations.md](docs/decisions/0005-database-foundation-and-migrations.md)
- ADR-0006 (Cookie JWT, rotating refresh & CSRF auth): [docs/decisions/0006-cookie-jwt-csrf-authentication.md](docs/decisions/0006-cookie-jwt-csrf-authentication.md)
- ADR-0007 (GitHub App two-stage PKCE, token cache & retention): [docs/decisions/0007-github-app-integrations.md](docs/decisions/0007-github-app-integrations.md)
- ADR-0008 (Ingestion schema, storage, versioning & file security): [docs/decisions/0008-ingestion-storage-and-versioning.md](docs/decisions/0008-ingestion-storage-and-versioning.md)
