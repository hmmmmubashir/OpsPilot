# OpsPilot

**OpsPilot** is an evidence-driven, Agentic AI software repository investigation platform built as a modular monolith with FastAPI, React + TypeScript, LangGraph, MCP, PostgreSQL (`pgvector`), and Redis.

> **Current Status (Task 04 — Authentication & Secure Session Management)**
> Local Argon2id registration/login/logout, short-lived `HttpOnly` JWT access cookies, rotating `refresh_tokens` with multi-tab grace window and reuse detection, HMAC CSRF protection, local Redis rate limiting, and React protected routes (`/login`, `/register`) are implemented on `http://127.0.0.1:5173` <-> `http://127.0.0.1:8000`.

---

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

Health endpoints:
- `GET http://127.0.0.1:8000/health`
- `GET http://127.0.0.1:8000/api/v1/health`

Run backend tests and linter:

```powershell
pytest -v
ruff check app tests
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

Run frontend tests and production build:

```powershell
npm test
npm run build
```

---

## 6. Project Structure & Documentation

### Engineering & Development
- Permanent engineering rules: [AGENTS.md](AGENTS.md)
- Coding standards: [docs/development/coding-standards.md](docs/development/coding-standards.md)
- Development roadmap: [docs/development/roadmap.md](docs/development/roadmap.md)

### Architecture Specifications
- Architecture index: [docs/architecture/overview.md](docs/architecture/overview.md)
- Product specification & MVP scope: [docs/architecture/product-overview.md](docs/architecture/product-overview.md)
- System architecture: [docs/architecture/system-architecture.md](docs/architecture/system-architecture.md)
- AI, LangGraph, RAG & MCP architecture: [docs/architecture/ai-architecture.md](docs/architecture/ai-architecture.md)
- Frontend architecture & design system: [docs/architecture/frontend-architecture.md](docs/architecture/frontend-architecture.md)
- Conceptual database design: [docs/architecture/database-design.md](docs/architecture/database-design.md)
- Security architecture: [docs/architecture/security-architecture.md](docs/architecture/security-architecture.md)

### Architecture Decision Records (ADRs)
- ADR-0001 (Foundation & modular monolith): [docs/decisions/0001-modular-monolith-foundation.md](docs/decisions/0001-modular-monolith-foundation.md)
- ADR-0002 (LangGraph & MCP tool isolation): [docs/decisions/0002-langgraph-multi-agent-and-mcp.md](docs/decisions/0002-langgraph-multi-agent-and-mcp.md)
- ADR-0003 (pgvector hybrid RAG, Celery & SSE): [docs/decisions/0003-pgvector-hybrid-rag-and-celery-sse.md](docs/decisions/0003-pgvector-hybrid-rag-and-celery-sse.md)
- ADR-0004 (Frontend design system & co-development): [docs/decisions/0004-frontend-design-system-and-state-stack.md](docs/decisions/0004-frontend-design-system-and-state-stack.md)
- ADR-0005 (Database foundation & composite-FK tenancy): [docs/decisions/0005-database-foundation-and-migrations.md](docs/decisions/0005-database-foundation-and-migrations.md)
- ADR-0006 (Cookie JWT, rotating refresh & CSRF auth): [docs/decisions/0006-cookie-jwt-csrf-authentication.md](docs/decisions/0006-cookie-jwt-csrf-authentication.md)
