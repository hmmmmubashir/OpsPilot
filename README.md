# OpsPilot

**OpsPilot — Evidence-Driven AI Software Repository Investigation Platform**

OpsPilot is a multi-tenant engineering investigation platform that connects GitHub repositories and technical documentation, builds hybrid vector/lexical/AST knowledge indexes, runs bounded multi-agent investigations grounded in verified source citations, and delivers approved code changes exclusively through human-gated GitHub pull requests.

Unlike a conventional AI coding assistant or chat wrapper that improvises answers from unconstrained prompts, OpsPilot separates **evidence retrieval**, **claim verification**, and **external write execution**:
- Investigation agents operate in a read-only sandbox over commit-pinned snapshots and uploaded documents.
- Every finding must cite exact retrieved evidence (`file_path`, line ranges, and commit/blob provenance) validated deterministically outside the LLM.
- No autonomous agent can push to a repository—every code modification must be compiled into an immutable SHA-256 proposal, independently approved by another authorized organization member, and delivered through a dedicated branch and pull request.

---

## Key Features

- **GitHub App Integration & Repository Explorer**: Two-stage GitHub App installation and OAuth + PKCE authorization, AES-256-GCM encrypted Redis installation token caching, multi-installation discovery, and tenant-scoped project repository linking.
- **Technical Documentation Ingestion**: Async ingestion pipeline for `.pdf`, `.docx`, `.md`/`.markdown`/`.mdx`, `.txt`, and `.rst` uploads with bounded parser resource limits, heuristic secret scanning, and local blob persistence.
- **Hybrid RAG (Dense + Lexical + Structural)**: Combines `pgvector` cosine similarity (`VECTOR(768)`), PostgreSQL full-text search (`GIN` index on `search_tsv` with identifier/path lexeme expansion), and OSKE graph traversal via Reciprocal Rank Fusion (`RRF`).
- **OSKE (OpsPilot Structural Knowledge Engine)**: Offline Tree-sitter AST parsing (`Python`, `Java`, `JavaScript`, `TypeScript`, `TSX`) that extracts modules, classes, interfaces, functions, methods, imports, and directed `IMPORTS`, `CALLS`, `EXTENDS`, `IMPLEMENTS`, `REFERENCES`, and `DEPENDS_ON` relationships with explicit resolution provenance (`statically_resolved`, `heuristically_inferred`, `ambiguous`, `unresolved`).
- **Commit-Pinned Historical Snapshots**: Every repository sync records an immutable `RepositorySnapshot` manifest (`repository_snapshots`, `repository_snapshot_files`) pinning exact `DocumentVersion` records and branch provenance so investigations target complete baselines or replay historical commits safely.
- **Bounded Multi-Agent LangGraph Investigations**: Deterministic 6-node `StateGraph` (`validate_request -> planner -> researcher -> hypothesis_analyst -> evidence_verifier -> report_composer`) with live SSE progress streaming (`Last-Event-ID` replay + polling fallback), structured investigation reports, and an interactive Evidence Explorer.
- **Deterministic Citation Verification**: `EvidenceCatalog` and `DeterministicCitationValidator` verify `[E#]` references against run scope, repository snapshot, authoritative paths, and line ranges, automatically downgrading unsupported zero-citation claims to `unsupported`.
- **Read-Only MCP Server**: Official Python MCP SDK STDIO server (`python -m app.mcp.server`) authenticated with hashed, project-scoped `mcp_tokens` exposing hybrid search, OSKE graph queries, snapshot listings, and investigation reports.
- **Human-in-the-Loop Action Governance & Provenance**: Create `CREATE_FILE`, `MODIFY_FILE`, `DELETE_FILE`, and `CREATE_PULL_REQUEST` proposals linked directly to investigation findings and `[E#]` evidence, enforced with canonical SHA-256 payload hashing, separation of duties, and independent review.
- **Controlled GitHub Execution & Post-Merge Re-Sync**: Verifies live upstream Git state, creates a dedicated `opspilot/proposal-...` branch (never pushing directly to the default branch), commits verified file operations, opens a pull request, records append-only audit trails, and re-syncs/re-indexes merged changes.

---

## Architecture

OpsPilot is organized as a **modular monolith** with strict unidirectional layer boundaries (`api -> services -> repositories -> models`, isolated `app/ai/`, and isolated `app/mcp/`). Asynchronous indexing, OSKE parsing, investigations, and GitHub write executions are committed to PostgreSQL first and dispatched reliably to Celery workers via a durable PostgreSQL outbox dispatcher.

```mermaid
flowchart TB
    User["Developer / Reviewer (Browser)"]
    MCPClient["External MCP Client (STDIO)"]

    subgraph Frontend["Frontend (React 19 + TypeScript + Vite)"]
        UI["Workspace UI, Landing Page & Approval Centre"]
        State["TanStack Query + Zustand + SSE Client"]
    end

    subgraph API["FastAPI Modular Monolith (:8000)"]
        Routes["REST & SSE Routes (/api/v1)"]
        Auth["Argon2id + HttpOnly JWT + Rotating Refresh + CSRF"]
        Services["Domain Services (Sync, Retrieval, Investigation, Governance)"]
        MCPServer["Read-Only MCP STDIO Server (app.mcp.server)"]
    end

    subgraph Workers["Async Execution & Durable Dispatch"]
        Dispatcher["PostgreSQL Durable Dispatcher"]
        Celery["Celery Worker (ingestion queue)"]
        Executor["ActionExecutor (Staged GitHub Writes)"]
    end

    subgraph AI["AI & Knowledge Subsystem (app/ai)"]
        OSKE["Tree-sitter OSKE Parser & Graph Resolver"]
        RAG["Hybrid RAG (Dense + Lexical + Structural + RRF)"]
        LangGraph["Bounded LangGraph StateGraph + DeterministicCitationValidator"]
    end

    subgraph Data["Local Data & Model Runtime"]
        PG["PostgreSQL 16 + pgvector (0.8.7)"]
        Redis["Redis 7 (Celery Broker, Rate Limits, Encrypted Token Cache)"]
        Blobs["LocalBlobStorage (.local_storage)"]
        Ollama["Ollama Runtime (:11434): nomic-embed-text:v1.5 & qwen3:4b-instruct"]
    end

    GitHub["GitHub App & Git Data / PR APIs"]

    User --> UI
    UI --> State --> Routes
    MCPClient <-->|JSON-RPC STDIO| MCPServer
    Routes --> Auth --> Services
    MCPServer --> Services

    Services --> PG
    Services --> Redis
    Services --> Blobs
    Services -.->|Commit Jobs First| Dispatcher --> Redis --> Celery
    Celery --> OSKE
    Celery --> RAG
    Celery --> LangGraph
    Celery --> Executor

    RAG <--> PG
    OSKE <--> PG
    RAG --> Ollama
    LangGraph --> RAG
    LangGraph --> Ollama
    Executor --> GitHub
    Services -->|Read-Only Discovery & Sync| GitHub
```

### Major Data Flows

1. **Ingestion, OSKE & Indexing Flow**: GitHub repository sync or document upload saves raw metadata and files, filters out binaries/secrets, stores normalized `DocumentVersion` content and immutable `RepositorySnapshot` manifests in PostgreSQL, and triggers durable Celery tasks for chunking + `768`-dim embedding (`document_chunks`) and Tree-sitter OSKE extraction (`code_entities`, `code_relationships`).
2. **Investigation & Evidence Streaming Flow**: An authorized user submits a question (optionally pinned to a repository or historical snapshot). The Celery worker executes the bounded 6-stage LangGraph pipeline using hybrid RRF retrieval and local `qwen3:4b-instruct`, emits persisted `investigation_events` streamed over SSE, and stores validated `[E#]` findings and citations.
3. **Action Governance & Execution Flow**: A user links investigation findings and evidence into a draft `ActionProposal`. On submission, OpsPilot freezes a canonical JSON payload + `payload_sha256` against the latest complete default-branch snapshot and blob SHAs. A different `owner` or `admin` approves the proposal, and `ActionExecutor` executes staged Git Data operations on a dedicated branch to open a pull request.

---

## Technology Stack

| Category | Technologies |
|---|---|
| **Frontend** | React 19, TypeScript (strict), Vite 6, Tailwind CSS v4, `shadcn/ui` (`Radix UI`), TanStack Query v5, Zustand v5, React Router v7, Framer Motion, Lucide React |
| **Backend** | Python 3.12+, FastAPI, SQLAlchemy 2, Pydantic v2 (`pydantic-settings`), `psycopg` 3, Alembic, PyJWT, `pwdlib[argon2]`, `cryptography`, `httpx`, `pypdf`, `python-docx`, `pathspec`, Official Python MCP SDK (`mcp`) |
| **AI & Analysis** | LangGraph, Ollama (`qwen3:4b-instruct` Q4_K_M generation, `nomic-embed-text:v1.5` 768-dim embeddings), Tree-sitter (`0.24.0` with Python, Java, JavaScript, TypeScript/TSX grammars), optional CPU `fastembed` fallback |
| **Infrastructure** | PostgreSQL 16 + `pgvector`, Redis 7, Celery 5, Docker Compose |

---

## How OpsPilot Works

1. **Create an organization and project**: Registration atomically creates a default organization and `owner` membership; teams can add existing users with `owner`, `admin`, `member`, or `viewer` roles.
2. **Connect a GitHub repository**: An organization owner or admin completes the two-stage GitHub App installation and OAuth + PKCE handshake and links accessible repositories to a project.
3. **Synchronize repository contents**: OpsPilot fetches the default branch HEAD, tree manifest, and allowed source files asynchronously, scanning for secrets and recording a complete `RepositorySnapshot`.
4. **Chunk and index sources & documentation**: Uploaded technical documents and synced code files are chunked deterministically and embedded into PostgreSQL `document_chunks` (`VECTOR(768)`).
5. **Extract OSKE structural knowledge**: Tree-sitter parses supported source files (`Python`, `Java`, `JS`, `TS`, `TSX`), extracting AST entities and resolving intra-repo imports, calls, and inheritance relationships.
6. **Initiate an investigation**: A member, admin, or owner launches an investigation scoped to a project, repository, or specific snapshot and tracks progress live via SSE.
7. **Agents investigate retrieved evidence**: The LangGraph `planner`, `researcher`, and `hypothesis_analyst` iterate within strict budgets over hybrid search results and bounded evidence catalogs.
8. **Verify findings and compose the report**: The `evidence_verifier` and `DeterministicCitationValidator` confirm every `[E#]` citation's scope, path, and line numbers before `report_composer` persists the report.
9. **Propose a linked code change**: From an investigation (`completed` or `partial`), a user selects supporting findings and evidence items to draft a `CREATE_FILE`, `MODIFY_FILE`, `DELETE_FILE`, or `CREATE_PULL_REQUEST` proposal.
10. **Independent human approval**: Another authorized `owner` or `admin` (never the proposal author) reviews the exact diff, canonical payload hash, baseline freshness, and provenance links before approving or rejecting.
11. **Execute via dedicated GitHub branch & PR**: OpsPilot re-verifies payload integrity, GitHub permissions, and live upstream blob/commit SHAs, then creates a dedicated `opspilot/proposal-...` branch, commits the changes, and opens a pull request. **OpsPilot never pushes directly to the repository's default branch.**
12. **Human review & merge**: Engineers review and merge (or close) the pull request natively in GitHub.
13. **Post-merge sync & re-indexing**: Triggering repository sync ingests the merge commit as a new `RepositorySnapshot`, updating chunks and OSKE graphs while preserving earlier snapshots for historical replay.

---

## AI and RAG Architecture

### Indexing & Embeddings (`app/ai/rag/`)
- **Embedding Model**: `nomic-embed-text:v1.5` (`768` dimensions) served locally via Ollama, applying `search_document:` for indexed chunks and `search_query:` for retrieval queries, and recording model name and immutable digest metadata (`v1.5@...`) alongside each chunk.
- **Non-Truncating Input Validation**: Both `OllamaEmbeddingProvider` (`truncate: False`) and the optional CPU `FastEmbedOnnxProvider` explicitly reject inputs exceeding model context limits rather than silently truncating content.
- **Structure-Aware Chunking**: Documentation chunkers split by Markdown/RST/PDF sections and headings; code chunkers respect line boundaries with configurable target (`500`), overlap (`75`), and hard maximum (`1000`) token limits.

### Three-Lane Hybrid Retrieval & RRF (`app/ai/retrieval/`)
- **Scope Resolution**: `ScopeResolver` pins queries to exact `(organization_id, project_id)` tenants and resolves `repository_id` / `snapshot_id` filters to immutable `DocumentVersion` sets so mixed commits are never conflated.
- **Dense Lane**: `pgvector` cosine distance over `document_chunks.embedding` (`HNSW` index with `hnsw.iterative_scan = strict_order` and `ef_search = 64`).
- **Lexical Lane**: PostgreSQL `GIN`-indexed `tsvector` (`search_tsv`) paired with identifier-aware lexeme extraction (splitting `snake_case`, `CamelCase`, and file paths) and controlled `OR` fallback.
- **Structural Lane (OSKE)**: Matches entities by symbol/path and expands up to `2` hops across `IMPORTS`, `CALLS`, `EXTENDS`, `IMPLEMENTS`, `REFERENCES`, and `DEPENDS_ON` edges (`seed_limit=12`, `max_expanded=40`), surfacing exact resolution provenance.
- **Reciprocal Rank Fusion**: Combines ranked lane candidates using RRF (`k = 60` by default) and builds line-bounded `RetrievedEvidence` items while degrading gracefully if an individual non-fatal lane times out.

### Multi-Agent LangGraph & Verification (`app/ai/agents/`, `app/ai/graphs/`)
- **Bounded `StateGraph`**: Executes `validate_request -> planner -> researcher -> hypothesis_analyst -> evidence_verifier -> report_composer` with hard caps on duration (`180s`), research loops (`2`), retrieval calls (`8`), evidence items (`16`), and prompt context (`12,000` chars).
- **Prompt-Injection Defense**: Repository snippets and document excerpts are enclosed in untrusted-input boundaries and never granted write tool execution.
- **Context Fitting & Citation Guard**: `InvestigationAgentSuite` trims evidence excerpts deterministically to stay within `AI_LLM_CONTEXT_WINDOW` (`4096` tokens default). `DeterministicCitationValidator` rejects unknown `[E#]` references, tenant/snapshot mismatches, wrong file paths, or out-of-range line claims, and `enforce_support_classification()` downgrades any `supported` or `partially_supported` finding with zero surviving citations to `unsupported`.

---

## Human-in-the-Loop Governance

| Mechanism | How It Works |
|---|---|
| **Action Proposals** | Stored in `action_proposals` (`DRAFT -> PENDING_APPROVAL -> APPROVED` / `REJECTED` / `CANCELLED` / `EXPIRED` / `STALE`), supporting `CREATE_FILE`, `MODIFY_FILE`, `DELETE_FILE`, and `CREATE_PULL_REQUEST`. |
| **Canonical Payload & SHA-256** | Submitting a proposal normalizes line endings (LF) and Unicode (NFC), serializes a versioned canonical JSON payload (`v1.0`), and stores `payload_sha256`. Any modification or tamper fails verification before approval or execution. |
| **Separation of Duties** | The proposal creator (`created_by_user_id`) cannot approve, reject, or execute their own proposal. Only a distinct organization `owner` or `admin` can approve; `owner`, `admin`, or `member` (excluding the approver/author constraints enforced server-side) must explicitly trigger execution. |
| **Baseline & Freshness Locks** | Proposals must anchor to a `complete` default-branch `RepositorySnapshot` with matching `commit_sha` and manifest `git_blob_sha` values. Transactions acquire row locks (`Repository -> ActionProposal -> ActionExecution -> IngestionJob`) to block submission/approval while a repo sync is active or stale. |
| **Staged Execution & Reconciliation** | `ActionExecutor` advances checkpoints (`PREFLIGHT -> BRANCH_OBJECTS_CREATED -> BRANCH_CREATED -> PULL_REQUEST_CREATED -> REMOTE_VERIFIED -> COMPLETED`). Ambiguous network failures enter `NEEDS_RECONCILIATION` with deterministic branch/PR lookup and retry controls. |
| **Append-Only Audit Trail** | Database triggers and service records persist immutable `ProposalAuditEvent` and `ActionExecutionAuditEvent` entries across every creation, submission, decision, cancellation, and execution transition. |

---

## Installation and Local Setup

### Prerequisites

- **Python**: 3.12+
- **Node.js**: 20+ (with `npm`)
- **Docker Desktop** (or Docker Engine with Docker Compose)
- **Git**
- **Ollama** (required for live local AI embeddings and investigation inference; not required for offline deterministic tests)

### 1. Clone and Configure Environment *(Required)*

```powershell
git clone https://github.com/hmmmmubashir/OpsPilot.git
cd OpsPilot
Copy-Item .env.example .env
Copy-Item frontend\.env.example frontend\.env
```

Edit `.env` to set non-placeholder secrets (`POSTGRES_PASSWORD`, `AUTH_JWT_SECRET_KEY`, `AUTH_CSRF_SECRET_KEY`, `INTEGRATION_ENCRYPTION_KEY`) and, if connecting GitHub repositories, your GitHub App settings. Never commit `.env`, `frontend/.env`, or `backend/.secrets/` private keys.

### 2. Start PostgreSQL (`pgvector`) & Redis *(Required)*

```powershell
docker compose up -d
docker compose ps
```

*(Optional)* Run the containerized backend API, Celery worker, and dispatcher instead of native processes with `docker compose --profile app up -d`.

### 3. Install Backend Dependencies & Apply Migrations *(Required)*

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
alembic upgrade head
```

*(Optional)* Install CPU ONNX FastEmbed fallback (`pip install -e ".[ai-cpu]"`) or use pinned dependencies (`pip install -r requirements.lock`).

### 4. Install Ollama & Pull Local AI Models *(Required for Live AI Investigations)*

Install [Ollama](https://ollama.com) (validated locally on Windows with `Ollama 0.40.26`), start the daemon, and pull the configured models:

```powershell
ollama pull nomic-embed-text:v1.5
ollama pull qwen3:4b-instruct
```

### 5. Start Backend, Workers, and Frontend *(Required)*

Run each service in its own terminal (backend commands assume `backend\.venv` is active):

```powershell
# Terminal 1 — FastAPI backend (port 8000)
cd backend
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

# Terminal 2 — Celery worker (Windows uses --pool=solo; Linux/macOS can omit --pool=solo)
cd backend
celery -A app.workers.celery_app worker --loglevel=INFO --pool=solo --queues=ingestion

# Terminal 3 — PostgreSQL durable outbox dispatcher
cd backend
python -m app.workers.dispatcher

# Terminal 4 — React + Vite frontend (port 5173)
cd frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

> **Local Cookie Consistency**: Keep both frontend (`http://127.0.0.1:5173`) and backend (`http://127.0.0.1:8000`) on matching hostnames (`127.0.0.1` by default in `.env.example`) so `SameSite=Lax` `HttpOnly` cookies and `X-CSRF-Token` headers operate across ports.

### 6. Start Read-Only MCP Server *(Optional)*

Generate a project-scoped MCP token (`opmcp_...`) in **Project -> MCP Tokens**, then run:

```powershell
cd backend
$env:OPSPILOT_MCP_TOKEN = "opmcp_your_project_token_here"
python -m app.mcp.server
```

---

## Configuration

All backend settings are loaded and validated via Pydantic (`backend/app/core/config.py`) from `.env`. Refer to [`.env.example`](.env.example) for the complete list of defaults.

| Group | Key Variables | Purpose |
|---|---|---|
| **Database** | `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_TEST_DB`, `POSTGRES_HOST`, `POSTGRES_PORT` | Primary application database and isolated `opspilot_test` integration database |
| **Redis & Workers** | `REDIS_HOST`, `REDIS_PORT`, `REDIS_DB`, `CELERY_BROKER_DB` | Rate limits / encrypted GitHub token cache (`REDIS_DB=0`) isolated from Celery broker (`CELERY_BROKER_DB=1`) |
| **Authentication & CORS** | `AUTH_JWT_SECRET_KEY`, `AUTH_CSRF_SECRET_KEY`, `AUTH_ACCESS_TOKEN_EXPIRE_MINUTES`, `AUTH_REFRESH_TOKEN_EXPIRE_DAYS`, `AUTH_REFRESH_GRACE_SECONDS`, `AUTH_COOKIE_SECURE`, `AUTH_COOKIE_SAMESITE`, `CORS_ORIGINS`, `FRONTEND_BASE_URL` | `HS256` short-lived JWT cookies (`15m`), rotating refresh tokens (`7d` with `10s` multi-tab grace), HMAC CSRF, and allowed origins |
| **GitHub App** | `GITHUB_APP_ID`, `GITHUB_APP_SLUG`, `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET`, `GITHUB_APP_PRIVATE_KEY_PATH`, `GITHUB_APP_SETUP_URL`, `GITHUB_APP_OAUTH_CALLBACK_URL` | Two-stage installation + OAuth/PKCE callbacks and RS256 App JWT signing (via mounted `.pem` key outside Git) |
| **Encryption** | `INTEGRATION_ENCRYPTION_KEY`, `INTEGRATION_ENCRYPTION_PREVIOUS_KEYS` | Versioned AES-256-GCM key (`v1:<base64_32_bytes>`) for encrypting cached GitHub tokens at rest with key rotation support |
| **Ollama & Models** | `AI_OLLAMA_BASE_URL`, `AI_EMBEDDING_PROVIDER`, `AI_EMBEDDING_MODEL`, `AI_EMBEDDING_MODEL_REVISION`, `AI_EMBEDDING_DIM`, `AI_LLM_PROVIDER`, `AI_LLM_MODEL`, `AI_LLM_CONTEXT_WINDOW` | Local Ollama endpoint (`http://127.0.0.1:11434`), `nomic-embed-text:v1.5` locked to `768` dimensions, and `qwen3:4b-instruct` with `4096` context |
| **Frontend** | `VITE_API_BASE_URL` | Base URL used by `apiClient` in `frontend/.env` (`http://127.0.0.1:8000`) |

---

## Testing

OpsPilot strictly separates **offline automated test suites** (using PostgreSQL/Redis + deterministic embedding/LLM test doubles and mocked HTTP transports) from **opt-in live integration tests**.

### Automated Offline Suites, Linting & Builds *(Default CI)*

Requires Docker PostgreSQL and Redis running for backend integration tests:

```powershell
# Backend tests (verified: 228 passed, 4 opt-in live tests skipped)
cd backend
.\.venv\Scripts\pytest.exe tests -q

# Backend linting & Alembic schema drift check
.\.venv\Scripts\ruff.exe check app tests
.\.venv\Scripts\alembic.exe check

# Frontend unit/component tests (verified: 11 test files, 51 passed) & production build
cd ..\frontend
npm.cmd test
npm.cmd run build
```

### Optional Live Integration Tests & Benchmarks

These suites are skipped by default and require explicit opt-in flags:

- **Live Local Ollama Validation** (requires Ollama running with `nomic-embed-text:v1.5` and `qwen3:4b-instruct`):

  ```powershell
  cd backend
  $env:OPSPILOT_RUN_LIVE_OLLAMA_TESTS = "1"
  .\.venv\Scripts\pytest.exe tests\test_local_ai_runtime_live.py -v
  ```

- **Retrieval Evaluation Benchmark** (18-query corpus across 8 categories; defaults to deterministic offline provider unless `--provider ollama` is passed):

  ```powershell
  cd backend
  .\.venv\Scripts\python.exe -m app.ai.evaluation.runner --output-md ..\docs\evaluation\retrieval-benchmark-report.md
  ```

- **Live GitHub Controlled Write Harness** (targets a disposable test repository **only**, never a production repo):

  ```powershell
  cd backend
  $env:OPSPILOT_RUN_LIVE_GITHUB_TESTS = "1"
  $env:OPSPILOT_LIVE_GITHUB_TEST_REPO = "owner/disposable-sandbox-repo"
  $env:OPSPILOT_LIVE_GITHUB_INSTALLATION_ID = "<installation-id>"
  .\.venv\Scripts\pytest.exe tests\test_github_execution_live.py -v
  ```

---

## Security

- **Multi-Tenant Isolation**: Every project-owned resource enforces composite foreign keys `(organization_id, project_id)` at the database level and scopes every SQL, vector, graph, and MCP query by tenant. Inaccessible cross-tenant resources return `404`.
- **Role-Based Access Control (RBAC)**: Four server-enforced organization roles (`owner`, `admin`, `member`, `viewer`) with transaction-safe last-owner protection and strict separation of duties on approvals and executions.
- **Session & CSRF Protection**: Passwords hashed with Argon2id; short-lived JWT access cookies and rotating opaque SHA-256 refresh tokens stored in `HttpOnly` cookies (never `localStorage`) with multi-tab refresh grace windows and reuse detection; mutating routes protected by HMAC-signed CSRF validation (`X-CSRF-Token`) and Redis rate limiting.
- **Secret Hygiene & Ingestion Filtering**: Repository sync filters `.env*`, private keys, binaries, and lockfiles, scans ingested text and proposed diffs for embedded secrets, encrypts Redis-cached GitHub tokens using AES-256-GCM, and redacts secrets from logs and API errors.
- **Least-Privilege GitHub App Permissions**: Repository discovery and sync operate with `contents: read` and `metadata: read`; write execution explicitly verifies `contents: write`, `pull_requests: write`, and `metadata: read` on the installation before creating branches or pull requests.
- **Prompt-Injection & Payload Integrity Guards**: Untrusted source files and docs are delimited from system instructions in LangGraph and MCP tools; approved write payloads are locked by canonical SHA-256 hashes, verified `RepositorySnapshot` commits, and live Git blob SHAs.

---

## Project Structure

```text
OpsPilot/
├── AGENTS.md                  # Permanent modular-monolith, AI safety & coding rules
├── docker-compose.yml         # PostgreSQL (pgvector), Redis, and optional containerized app profile
├── .env.example               # Complete environment template
├── backend/
│   ├── alembic.ini            # Alembic configuration
│   ├── pyproject.toml         # Python 3.12+ dependencies, Ruff & pytest config
│   ├── migrations/versions/   # 18 Alembic schema migrations (foundation through provenance)
│   ├── app/
│   │   ├── main.py            # FastAPI app factory, CORS, lifespan hooks
│   │   ├── core/              # Settings, Argon2id/JWT/CSRF security, AES-GCM crypto, rate limits
│   │   ├── db/                # SQLAlchemy 2 engine, session factory, Base metadata
│   │   ├── models/            # Tenant, Auth, GitHub, Ingestion, RAG, OSKE, Investigation, Governance models
│   │   ├── schemas/           # Pydantic v2 DTOs
│   │   ├── repositories/      # Tenant-scoped SQLAlchemy 2 persistence layer
│   │   ├── services/          # Business workflows, RBAC, approval integrity, staged GitHub execution
│   │   ├── api/               # REST routes, SSE investigation stream, RBAC dependencies
│   │   ├── integrations/      # GitHub App JWT/PKCE & Git Data/PR REST client
│   │   ├── ingestion/         # File/path filtering, PDF/DOCX/text parsers, secret scanning
│   │   ├── storage/           # LocalBlobStorage abstraction
│   │   ├── workers/           # Celery app, ingestion/AI/execution tasks, durable PostgreSQL dispatcher
│   │   ├── ai/                # Isolated LangGraph graph, agent nodes, citation validator, RAG, OSKE, eval
│   │   └── mcp/               # Official Python MCP SDK STDIO server & mcp_tokens auth
│   └── tests/                 # Unit, DB/Redis integration, concurrency, and opt-in live tests
├── frontend/
│   ├── package.json           # React 19, TypeScript, Vite, Tailwind CSS v4, Vitest config
│   └── src/
│       ├── components/        # AppShell, Sidebar, TopBar, CommandPalette, shadcn/ui primitives
│       ├── features/          # Domain UI modules (landing, auth, workspaces, projects, repos, ingestion, investigations, approvals)
│       ├── hooks/             # TanStack Query hooks & SSE subscription helpers
│       ├── pages/             # Route-level pages (/, /app, /projects, /repositories, /investigations, /approvals, /activity, /integrations, /settings)
│       ├── services/          # Typed fetch apiClient + domain API wrappers
│       ├── stores/            # Minimal Zustand UI & active workspace stores
│       └── __tests__/         # Vitest + Testing Library component/integration tests
├── docs/
│   ├── architecture/          # System, AI, ingestion, MCP, security, DB & frontend specs
│   ├── decisions/             # ADRs 0001–0008
│   ├── development/           # Coding standards and roadmap
│   └── evaluation/            # Offline & live Ollama retrieval/runtime validation reports
└── infrastructure/            # Docker PostgreSQL pgvector initialization scripts
```

Further technical specifications and Architecture Decision Records (`ADR-0001` through `ADR-0008`) are available in [`docs/architecture/overview.md`](docs/architecture/overview.md) and [`AGENTS.md`](AGENTS.md).

---

## Limitations and Future Improvements

### Current Limitations
- **GitHub Only**: Repository discovery, synchronization, and pull request execution support GitHub Apps only (no GitLab, Bitbucket, Jira, Slack, or APM connectors).
- **Scoped Language Grammars for OSKE**: Tree-sitter structural entity and relationship extraction supports `Python`, `Java`, `JavaScript`, `TypeScript`, and `TSX`; other allowed text/config extensions are still indexed via hybrid chunk search without AST graphs.
- **Default-Branch Proposal Baselines**: Action proposals target the repository's verified default branch baseline (`RepositorySnapshot` on default branch) rather than arbitrary non-default base branches.
- **Local-First Runtime & Storage**: Raw uploads and cached artifacts use `LocalBlobStorage`; Ollama `0.40.26` caps `nomic-embed-text:v1.5` internally at `2048` serving tokens (accommodated by `AI_CHUNK_MAX_TOKENS=1000`, while oversized raw inputs fail explicitly) and cold CUDA model loads can approach default `30–60s` client timeouts on laptop GPUs.
- **No OCR & STDIO-Only MCP**: Scanned/image-only PDFs fail explicitly (`pdf_no_extractable_text`), and the MCP server supports local `STDIO` transport rather than streamable HTTP with OAuth 2.1.
- **Evaluation Scale**: Automated retrieval and live local-model validation currently rest on an 18-query synthetic benchmark corpus (`opspilot_benchmark_v1`), 3 synthetic end-to-end local-model investigations, and controlled sandbox GitHub validation rather than large-scale multi-repository benchmarks.

### Planned Future Directions
- Additional configurable LLM and cloud object storage (`S3`/`R2`) providers beyond local Ollama and filesystem storage.
- Expanded Tree-sitter language extractors (e.g., Go, Rust) and cross-file resolution coverage.
- Streamable HTTP MCP transport with OAuth 2.1 and automated cross-commit behavioral diff comparisons.
- Larger real-world repository benchmarking, persisted evaluation/telemetry runs, and optional webhook-triggered synchronization.

---

## Author

Mubashir Ahmed

B.Tech Computer Science and Engineering  
Muffakham Jah College of Engineering & Technology  
Hyderabad, India
