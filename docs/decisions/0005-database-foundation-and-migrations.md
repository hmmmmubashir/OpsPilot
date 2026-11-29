# ADR-0005: Database Foundation, Composite-FK Multi-Tenancy & Migration Strategy

- **Status**: Accepted
- **Date**: 2026-11-25

## Context

Task 03 establishes OpsPilot's PostgreSQL persistence layer (`users`, `organizations`, `memberships`, `projects`) and Alembic migration pipeline, while preparing for future project-owned resources (`repositories`, `documents`, `document_chunks`, `investigations`, `approval_requests`, and the future OpsPilot Structural Knowledge Engine / OSKE).

Two key architectural risks needed addressing upfront:
1. **Cross-tenant data mismatch**: A single-column `project_id` foreign key on child tables allows an application bug to insert a row where `organization_id` points to Organization A while `project_id` belongs to Organization B.
2. **Driver & migration simplicity**: Mixing sync Alembic migrations with async-only drivers requires dual connection strings or custom async runner boilerplate.

## Decision

1. **SQLAlchemy 2.0 + `psycopg` (v3) Sync Engine with Connection Pooling**:
   - Use `postgresql+psycopg://` built safely via `sqlalchemy.engine.URL.create(...)` from `pydantic-settings`.
   - Configure `pool_pre_ping=True`, `pool_size`, `max_overflow`, and `pool_timeout`, and share the exact same driver across FastAPI `def` endpoints, Alembic migrations, and future Celery workers.
2. **Composite-FK Multi-Tenancy Enforcement on `projects`**:
   - Add `UniqueConstraint("organization_id", "id", name="uq_projects_organization_id_id")` on `projects`.
   - All future project-owned tables (including OSKE AST/graph/vector tables) must carry both `organization_id` and `project_id` and enforce a composite foreign key `(organization_id, project_id) REFERENCES projects(organization_id, id)`.
3. **Standardized Constraint Naming & Idempotent `pgvector` Extension**:
   - Define `MetaData(naming_convention=...)` in `app/db/base.py` so every PK, FK, unique, check, and index name is deterministic across upgrades and downgrades.
   - Enable `CREATE EXTENSION IF NOT EXISTS vector` in the initial Alembic migration while deferring vector/embedding columns until the local embedding model and dimensions are finalized.
4. **Isolated `opspilot_test` Database for Automated Tests**:
   - Execute `pytest` database tests against a dedicated local `opspilot_test` database migrated via Alembic, wrapping each test in a rolled-back outer transaction + savepoint (`join_transaction_mode="create_savepoint"`) so dev data in `opspilot` is never modified.

## Consequences

- **Positive**: Database-enforced cross-tenant consistency, clean Alembic autogenerate diffs, zero paid dependencies, and fast isolated PostgreSQL tests.
- **Negative**: Every future project-owned migration must include `organization_id` alongside `project_id` in its foreign key definition.
