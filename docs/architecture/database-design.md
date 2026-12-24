# OpsPilot Database Design & Implementation Status

> **Implementation Status (Alembic Head `9c8e1d4a7b55`)**: Core tenant tables (`users`, `organizations`, `memberships`, `projects`), session security (`refresh_tokens`), GitHub integrations & repositories (`integrations`, `repositories`), versioned ingestion (`documents`, `document_versions`, `ingestion_jobs`), pgvector hybrid RAG (`document_chunks`), Tree-sitter OSKE (`repository_snapshots`, `repository_snapshot_files`, `code_analysis_runs`, `code_entities`, `code_relationships`), multi-agent investigations & SSE logs (`investigations`, `investigation_evidence`, `investigation_findings`, `investigation_agent_steps`, `investigation_events`), and read-only MCP credentials (`mcp_tokens`) are **implemented** in `backend/app/models/` and `backend/migrations/versions/`.
> **Pending Entities:** `approval_requests` and `action_logs` remain blueprints for **Task 10 (Human-in-the-Loop Action Governance)**, while `conversations`, `tool_executions`, and `evaluation_results` remain deferred conceptual tables.

---

## 1. Tenancy & Ownership Model

OpsPilot is **organization-scoped** for multi-tenant isolation:
- **Organization** is the top-level tenant boundary.
- **Users** belong to organizations via **Memberships** with role-based permissions (`owner`, `admin`, `member`, `viewer`).
- **Projects** belong to an Organization and group connected **Repositories**, uploaded **Documents**, **Conversations**, **Investigations**, and future **OSKE** knowledge structures.
- **Composite Foreign-Key Tenant Enforcement**: `projects` defines a unique constraint `uq_projects_organization_id_id` on `(organization_id, id)`. All future project-owned resources (`repositories`, `documents`, `document_chunks`, `conversations`, `investigations`, `approval_requests`, and OSKE AST/graph tables) must include both `organization_id` and `project_id` and enforce a composite foreign key `(organization_id, project_id) REFERENCES projects(organization_id, id)`. This makes cross-tenant project mismatches impossible at the database level.
- Every query touching project artifacts or vector chunks **must** filter by `organization_id` and `project_id` to prevent cross-tenant leakage.

---

## 2. Conceptual Entity-Relationship Overview

```mermaid
erDiagram
    users ||--o{ memberships : "joins"
    organizations ||--o{ memberships : "has"
    organizations ||--o{ projects : "owns"
    organizations ||--o{ integrations : "configures"
    projects ||--o{ repositories : "links"
    projects ||--o{ documents : "contains"
    projects ||--o{ conversations : "hosts"
    projects ||--o{ investigations : "tracks"
    integrations ||--o{ repositories : "authenticates"
    repositories ||--o{ documents : "indexes_files_as"
    documents ||--o{ document_chunks : "splits_into"
    conversations ||--o{ investigations : "initiates"
    investigations ||--o{ agent_runs : "executes"
    investigations ||--o{ findings : "produces"
    investigations ||--o{ approval_requests : "proposes"
    investigations ||--o| evaluation_results : "scored_by"
    agent_runs ||--o{ tool_executions : "invokes"
    approval_requests ||--o{ action_logs : "audited_by"
```

---

## 3. Entity Specifications

### 3.1 `users`
- **Purpose**: Stores authenticated user identities.
- **Important Attributes**: `id` (UUID PK), `email`, `password_hash`, `full_name`, `is_active`, `created_at`, `updated_at`, `last_login_at`.
- **Relationships**: One-to-many with `memberships`; referenced as creator/actor in `projects`, `investigations`, `approval_requests`, and `action_logs`.
- **Ownership**: Global identity record; tenant access derived solely through `memberships`.
- **Constraints**: Unique normalized `email`; `NOT NULL` on `email` and `password_hash`; password hashes must never be serialized in API responses.

### 3.2 `organizations`
- **Purpose**: Top-level workspace and multi-tenant isolation boundary.
- **Important Attributes**: `id` (UUID PK), `name`, `slug`, `created_by_user_id` (FK -> `users.id`), `created_at`, `updated_at`.
- **Relationships**: One-to-many with `memberships`, `projects`, and `integrations`.
- **Ownership**: Owned by its workspace `owner` member(s) via `memberships`.
- **Constraints**: Unique `slug`; `NOT NULL` on `name` and `slug`.

### 3.3 `memberships`
- **Purpose**: Associates users with organizations and defines RBAC roles.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK -> `organizations.id`), `user_id` (FK -> `users.id`), `role` (`owner | admin | member | viewer`), `created_at`.
- **Relationships**: Many-to-one with `organizations` and `users`.
- **Ownership**: Managed by `owner` / `admin` roles within the parent `organization`.
- **Constraints**: Unique composite `(organization_id, user_id)`; check constraint on valid `role` values; every organization must retain at least one `owner`.

### 3.4 `projects`
- **Purpose**: Logical container for a codebase investigation scope (repositories, docs, conversations, investigations, and future OSKE code-knowledge structures).
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK -> `organizations.id`), `name`, `slug`, `description`, `status` (`active | archived`), `created_at`, `updated_at`.
- **Relationships**: Belongs to `organizations`; future parent to `repositories`, `documents`, `conversations`, `investigations`, and OSKE tables.
- **Ownership**: Owned by parent `organization`.
- **Constraints**: Unique composite `(organization_id, slug)`; unique composite `(organization_id, id)` (`uq_projects_organization_id_id`) enabling composite FKs from child tables; check constraint on `status` (`active`, `archived`); composite index `(organization_id, status)`.

### 3.5 `integrations`
- **Purpose**: Stores external provider connections (MVP: GitHub) at the organization level.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK -> `organizations.id`), `provider` (`github`), `display_name`, `external_account_id`, `encrypted_credentials`, `status` (`active | revoked | error`), `created_by_user_id` (FK -> `users.id`), `created_at`, `updated_at`.
- **Relationships**: Belongs to `organizations`; linked to `repositories`.
- **Ownership**: Owned by parent `organization`; modifiable only by `owner` / `admin`.
- **Constraints**: `provider` constrained to supported providers (`github` in MVP); `encrypted_credentials` stored encrypted at rest and never exposed in API/SSE/logs.

### 3.6 `repositories`
- **Purpose**: Tracks GitHub repositories connected to a project and their indexing state.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `project_id` (FK -> `projects.id`), `integration_id` (FK -> `integrations.id`), `owner_name`, `repo_name`, `default_branch`, `last_indexed_commit_sha`, `index_status` (`pending | indexing | ready | failed`), `last_synced_at`, `created_at`, `updated_at`.
- **Relationships**: Belongs to `projects` and `integrations`; source for indexed `documents`.
- **Ownership**: Owned by parent `project` / `organization`.
- **Constraints**: Unique `(project_id, owner_name, repo_name)`; check constraint on `index_status`.

### 3.7 `documents`
- **Purpose**: Represents both uploaded technical documentation files and indexed repository source files.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `project_id` (FK -> `projects.id`), `repository_id` (nullable FK -> `repositories.id`), `source_type` (`uploaded_doc | repo_file`), `title`, `file_path`, `mime_type`, `content_hash`, `commit_sha` (nullable), `status` (`pending | indexed | failed`), `created_by_user_id` (nullable FK), `created_at`, `updated_at`.
- **Relationships**: Belongs to `projects` (and optionally `repositories`); has many `document_chunks`.
- **Ownership**: Owned by parent `project` / `organization`.
- **Constraints**: Index on `(project_id, source_type, file_path)`; check constraint requiring `repository_id IS NOT NULL` when `source_type = 'repo_file'`.

### 3.8 `document_chunks`
- **Purpose**: Stores chunked text/code segments, line ranges, full-text search vectors, and `pgvector` embeddings for hybrid RAG.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `project_id` (FK -> `projects.id`), `document_id` (FK -> `documents.id`), `chunk_index`, `content`, `start_line` (nullable), `end_line` (nullable), `symbol_name` (nullable), `token_count`, `metadata_json` (JSONB), `search_tsv` (tsvector), `embedding` (`vector(N)`), `created_at`.
- **Relationships**: Belongs to `documents` and `projects`.
- **Ownership**: Owned by parent `project` / `organization`.
- **Constraints**: Unique `(document_id, chunk_index)`; `end_line >= start_line` when present; B-tree index on `(organization_id, project_id)`, GIN index on `search_tsv`, and `pgvector` HNSW index on `embedding`.

### 3.9 `conversations`
- **Purpose**: Groups related codebase questions and follow-up investigations within a project.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `project_id` (FK -> `projects.id`), `created_by_user_id` (FK -> `users.id`), `title`, `created_at`, `updated_at`.
- **Relationships**: Belongs to `projects` and `users`; has many `investigations`.
- **Ownership**: Owned by parent `project` / `organization` and initiated by `created_by_user_id`.
- **Constraints**: `NOT NULL` on `project_id`, `organization_id`, and `created_by_user_id`.

### 3.10 `investigations` *(Implemented; Task 09)*
- **Note**: Implemented alongside `investigation_evidence`, `investigation_findings`, `investigation_agent_steps`, and `investigation_events` with composite `(organization_id, project_id)` and snapshot/version FKs; conceptual `conversations`, `langfuse_trace_id`, `tool_executions`, `evaluation_results`, and Task 10 `approval_requests` / `action_logs` below reflect design blueprints rather than currently migrated tables.
- **Purpose**: Represents a single end-to-end AI investigation execution, its plan, final report, and replayable state.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `project_id` (FK -> `projects.id`), `conversation_id` (nullable FK -> `conversations.id`), `created_by_user_id` (FK -> `users.id`), `query_text`, `status` (`queued | running | completed | failed | cancelled`), `plan_json` (JSONB), `final_report_md`, `error_message` (nullable), `target_commit_sha` (nullable), `langfuse_trace_id` (nullable), `started_at`, `completed_at`, `created_at`.
- **Relationships**: Belongs to `projects` (and optionally `conversations`); has many `agent_runs`, `findings`, `approval_requests`; has one optional `evaluation_results`.
- **Ownership**: Owned by parent `project` / `organization`.
- **Constraints**: Check constraint on `status`; index on `(project_id, created_at DESC)`.

### 3.11 `agent_runs`
- **Purpose**: Captures each individual agent execution step inside a LangGraph investigation for observability and replay.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `investigation_id` (FK -> `investigations.id`), `agent_name` (`planner | repository | documentation | bug_investigator | verification | report`), `step_order`, `status` (`running | completed | failed`), `input_summary_json` (JSONB), `output_json` (JSONB), `prompt_tokens`, `completion_tokens`, `latency_ms`, `started_at`, `completed_at`.
- **Relationships**: Belongs to `investigations`; has many `tool_executions`.
- **Ownership**: Derived from parent `investigation` / `organization`.
- **Constraints**: Check constraint on valid `agent_name` and `status`; non-negative token/latency values; index on `(investigation_id, step_order)`.

### 3.12 `findings`
- **Purpose**: Stores structured investigation findings, verification verdicts, and explicit evidence citations.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `investigation_id` (FK -> `investigations.id`), `title`, `summary`, `severity` (`critical | high | medium | low | info`), `verification_status` (`verified | needs_evidence | refuted`), `confidence_score`, `evidence_json` (JSONB list of `{type, document_id, file_path, start_line, end_line, commit_sha, quote}`), `created_at`.
- **Relationships**: Belongs to `investigations`.
- **Ownership**: Derived from parent `investigation` / `organization`.
- **Constraints**: Check constraint requiring `confidence_score` in `[0.0, 1.0]`; `verification_status = 'verified'` must have non-empty `evidence_json` enforced at application/service validation.

### 3.13 `tool_executions`
- **Purpose**: Audits every retrieval or MCP tool invocation performed by an agent run.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `investigation_id` (FK -> `investigations.id`), `agent_run_id` (FK -> `agent_runs.id`), `tool_name`, `tool_source` (`internal_rag | mcp`), `arguments_json` (JSONB, sanitized), `output_summary_json` (JSONB), `status` (`success | error | blocked`), `duration_ms`, `created_at`.
- **Relationships**: Belongs to `agent_runs` and `investigations`.
- **Ownership**: Derived from parent `investigation` / `organization`.
- **Constraints**: Sanitized inputs only (no secrets); index on `(investigation_id, created_at)`.

### 3.14 `approval_requests`
- **Purpose**: Queues proposed external write actions (e.g., creating a GitHub issue or PR) awaiting explicit human decision.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `project_id` (FK -> `projects.id`), `investigation_id` (FK -> `investigations.id`), `requested_by_agent` (`report`), `action_type` (`github_create_issue | github_create_pr | github_comment`), `target_resource`, `payload_json` (JSONB), `rationale`, `status` (`pending | approved | rejected | executed | failed`), `reviewed_by_user_id` (nullable FK -> `users.id`), `reviewed_at` (nullable), `review_note` (nullable), `created_at`.
- **Relationships**: Belongs to `investigations` and `projects`; reviewed by `users`; triggers `action_logs`.
- **Ownership**: Owned by parent `project` / `organization`; reviewable only by authorized `owner` / `admin` / `member` (never `viewer`).
- **Constraints**: Check constraint on `status` and `action_type`; `reviewed_by_user_id` and `reviewed_at` required when `status IN ('approved', 'rejected', 'executed', 'failed')`.

### 3.15 `action_logs`
- **Purpose**: Immutable audit log of every human approval decision and external write execution attempt.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `approval_request_id` (FK -> `approval_requests.id`), `actor_user_id` (FK -> `users.id`), `event_type` (`approved | rejected | execution_started | execution_succeeded | execution_failed`), `external_reference` (nullable URL/ID, e.g. GitHub issue URL), `details_json` (JSONB), `created_at`.
- **Relationships**: Belongs to `approval_requests` and references `actor_user_id`.
- **Ownership**: Owned by parent `organization` (audit trail).
- **Constraints**: Append-only by application policy (no updates or deletes); `NOT NULL` on `actor_user_id` and `event_type`.

### 3.16 `evaluation_results`
- **Purpose**: Persists automated and human evaluation metrics, latency, token usage, and cost per investigation.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `investigation_id` (FK -> `investigations.id`), `retrieval_relevance_score` (nullable), `citation_accuracy_score` (nullable), `evidence_coverage_score` (nullable), `root_cause_accuracy_score` (nullable), `agent_completion_rate`, `total_latency_ms`, `total_tokens`, `estimated_cost_usd`, `evaluator_version`, `notes`, `created_at`.
- **Relationships**: Belongs to `investigations` (1:1 or latest-per-evaluator).
- **Ownership**: Owned by parent `organization`.
- **Constraints**: Normalized score columns constrained to `[0.0, 1.0]` when present; non-negative latency, tokens, and cost; unique `(investigation_id, evaluator_version)`.
