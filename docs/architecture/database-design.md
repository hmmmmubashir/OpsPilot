# OpsPilot Database Design & Implementation Status

> **Implementation Status (Alembic Head `c9e3a5b24d44`)**: Core tenant tables (`users`, `organizations`, `memberships`, `projects`), session security (`refresh_tokens`), GitHub integrations & repositories (`integrations`, `repositories`), versioned ingestion (`documents`, `document_versions`, `ingestion_jobs`), pgvector hybrid RAG (`document_chunks`), Tree-sitter OSKE (`repository_snapshots` with `branch_name` provenance, `repository_snapshot_files`, `code_analysis_runs`, `code_entities`, `code_relationships`), multi-agent investigations & SSE logs (`investigations`, `investigation_evidence`, `investigation_findings`, `investigation_agent_steps`, `investigation_events`), read-only MCP credentials (`mcp_tokens`), and Task 10 Milestones 1–1.2 action governance (`action_proposals`, `proposal_audit_events`, `proposal_idempotency_records` with PostgreSQL transition, immutability, and deferred commit-audit triggers) are **implemented** in `backend/app/models/` and `backend/migrations/versions/`.
> **Pending Entities:** Post-approval external write execution logs (`action_logs` for Milestone 2+) and deferred conceptual tables (`conversations`, `tool_executions`, `evaluation_results`).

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

### 3.14 `action_proposals`, `repository_snapshots.branch_name` & `proposal_idempotency_records` *(Implemented; Task 10 Milestones 1–1.4)*
- **Purpose**: Stores tenant-scoped, cryptographically hashed code modification and PR proposals (`CREATE_FILE`, `MODIFY_FILE`, `DELETE_FILE`, `CREATE_PULL_REQUEST`) awaiting explicit human governance decisions.
- **Snapshot Branch Provenance & Freshness (`repository_snapshots.branch_name`)**: Newly synced snapshots persist `branch_name` (`VARCHAR(255)`, constrained non-empty when non-null) captured directly from the fetched GitHub branch HEAD, protected by partial unique indexes `uq_repository_snapshots_repo_branch_commit_tree` (`WHERE branch_name IS NOT NULL`) and `uq_repository_snapshots_repo_legacy_commit_tree` (`WHERE branch_name IS NULL`), plus lookup index `ix_repo_snapshots_org_proj_repo_branch_status_created`. Legacy snapshots preserve `branch_name = NULL` (unknown provenance, never backfilled) so historical RAG/investigations stay intact while new proposal submissions reject unknown-branch, branch-mismatched, or non-latest snapshots. Proposal baseline queries (`OSKERepository.get_latest_snapshot_for_branch`) inspect the newest snapshot on the branch **regardless of status** ordered deterministically by `(created_at DESC, id DESC)`, failing closed whenever a newer `INCOMPLETE` snapshot supersedes an older `COMPLETE` snapshot, and coordinating against active `ingestion_jobs` (`job_type = 'repo_sync'`, `status IN ('queued', 'running')`) so in-flight syncs block submission/approval (`409`) without affecting unrelated job types (`knowledge_index`, `doc_extract`, `code_analysis`, `investigation`).
- **Important Attributes**: `id`, `organization_id`, `project_id`, `repository_id`, `requested_by_user_id`, `source_investigation_id`, `source_snapshot_id`, `action_type`, `title`, `description`, `target_branch`, `base_commit_sha`, `payload_schema_version` (`1.0`), `payload_json` (JSONB), `canonical_payload_snapshot` (Text), `payload_sha256`, `status` (`DRAFT | PENDING_APPROVAL | APPROVED | REJECTED | EXPIRED | CANCELLED | STALE`), `submitted_at`, `expires_at`, `reviewed_by_user_id`, `reviewed_at`, `decision_comment`, `approved_payload_sha256`, `cancelled_by_user_id`, `cancelled_at`, `cancellation_reason`, `stale_at`, `stale_reason`.
- **Relationships, Composite FKs, Lock Ordering & Cascade Semantics**: Enforces `(organization_id, project_id)` -> `projects`, `(organization_id, project_id, repository_id)` -> `repositories`, `(organization_id, requested_by_user_id)` -> `memberships` (`ON DELETE SET NULL`), `(organization_id, project_id, source_investigation_id)` -> `investigations`, and `(organization_id, project_id, repository_id, source_snapshot_id)` -> `repository_snapshots` (`ON DELETE CASCADE`). Mutating approval operations, `REPO_SYNC` enqueue/manual-retry paths, and sync worker claim/failure/recovery/finalization acquire PostgreSQL row locks in canonical order (`repositories FOR UPDATE -> action_proposals FOR UPDATE -> ingestion_jobs FOR UPDATE -> repository_snapshots`), paired with partial unique index `uq_ingestion_jobs_active_repo_sync` (`WHERE job_type = 'repo_sync' AND status IN ('queued', 'running')`). Explicit parent Organization, Project, or Repository deletion intentionally cascades removal of scoped proposals, snapshots, and `proposal_audit_events`, whereas direct `DELETE FROM action_proposals` while parents exist is blocked by trigger. Paired with `proposal_idempotency_records` (`uq_proposal_idem_actor_op_key`).
- **Constraints & Triggers**: Check constraints enforce non-null `source_snapshot_id` outside `DRAFT` (`ck_action_proposals_submitted_requires_snapshot`), 64-char SHA-256 digests, `canonical_payload_snapshot IS NOT NULL` once submitted, `reviewed_at` / `cancelled_at` / `stale_at` consistency, and `approved_payload_sha256 = payload_sha256` exclusively in `APPROVED`/`STALE` states. PostgreSQL trigger `trg_enforce_action_proposal_immutability` enforces `DRAFT` insertion, valid DAG transitions, reviewer metadata & non-self-approval, requester immutability outside membership deletion, and submitted payload/scope immutability. Deferred constraint trigger `trg_verify_proposal_audit_event_on_commit` verifies at `COMMIT` that every insert and status transition wrote its matching `proposal_audit_events` row.

### 3.15 `proposal_audit_events`, `action_executions` & `action_execution_audit_events` *(Implemented; Task 10 Milestones 1–2)*
- **`proposal_audit_events`**: Stores the append-only decision lifecycle (`CREATED`, `SUBMITTED`, `APPROVED`, `REJECTED`, `CANCELLED`, `EXPIRED`, `MARKED_STALE`) with `(proposal_id, sequence_no)` ordering, `actor_user_id`, `previous_status`, `new_status`, `payload_sha256`, and sanitized `decision_metadata_json`. Protected at the PostgreSQL level by `trg_prevent_proposal_audit_event_mutation` (`BEFORE UPDATE OR DELETE`, allowing deletes only during parent proposal/project/org cascades).
- **`action_executions` & `action_execution_audit_events`**: Tracks controlled execution (`1:1` per `proposal_id` via `uq_action_executions_proposal_id`, unique `idempotency_key` per org, and `(organization_id, project_id, id)` composite keys referenced by `ingestion_jobs.action_execution_id` for `job_type = 'action_execute'` paired with partial unique index `uq_ingestion_jobs_active_action_execute`). Stores explicit lifecycle `status` (`QUEUED | RUNNING | SUCCEEDED | FAILED | NEEDS_RECONCILIATION | CANCELLED`), staged progress `current_stage` (`QUEUED | PREFLIGHT | BRANCH_OBJECTS_CREATED | BRANCH_CREATED | PULL_REQUEST_CREATED | REMOTE_VERIFIED | COMPLETED`), deterministic target/created branch names, GitHub tree/commit SHAs, `created_pull_request_number`, `pull_request_url`, and `remote_verification_json`. Protected by `trg_enforce_action_execution_immutability` (DAG transitions, immutable scope/hash/branch, terminal `SUCCEEDED`/`CANCELLED` lock), `trg_verify_action_execution_audit_on_commit` (deferred commit audit verification), and `trg_prevent_action_execution_audit_event_mutation`. All executor stage checkpoints, retry/failure handlers, stale recovery (`SKIP LOCKED`), and task failure handlers strictly follow canonical lock ordering **`repositories -> action_proposals -> action_executions -> ingestion_jobs -> repository_snapshots`**, mapping ambiguous external-write checkpoints (`BRANCH_OBJECTS_CREATED`, `BRANCH_CREATED`, `PULL_REQUEST_CREATED`, `REMOTE_VERIFIED`, or recorded remote SHA/PR number) to `NEEDS_RECONCILIATION` on failure/exhaustion.

### 3.16 `evaluation_results`
- **Purpose**: Persists automated and human evaluation metrics, latency, token usage, and cost per investigation.
- **Important Attributes**: `id` (UUID PK), `organization_id` (FK), `investigation_id` (FK -> `investigations.id`), `retrieval_relevance_score` (nullable), `citation_accuracy_score` (nullable), `evidence_coverage_score` (nullable), `root_cause_accuracy_score` (nullable), `agent_completion_rate`, `total_latency_ms`, `total_tokens`, `estimated_cost_usd`, `evaluator_version`, `notes`, `created_at`.
- **Relationships**: Belongs to `investigations` (1:1 or latest-per-evaluator).
- **Ownership**: Owned by parent `organization`.
- **Constraints**: Normalized score columns constrained to `[0.0, 1.0]` when present; non-negative latency, tokens, and cost; unique `(investigation_id, evaluator_version)`.
