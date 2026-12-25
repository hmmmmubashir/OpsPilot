# OpsPilot Security Architecture

## 1. Security Objectives

OpsPilot connects to source repositories, technical documentation, LLM providers, and external GitHub APIs. Security is built around four non-negotiable guarantees:
1. **Strict multi-tenant isolation** across organizations and projects.
2. **Human-in-the-loop gating** for every external write operation.
3. **Prompt-injection resilience** by treating all repository code and uploaded docs as untrusted input.
4. **Zero secret exposure** in logs, API responses, SSE streams, database plain-text columns, or frontend bundles.

---

## 2. Trust Boundaries

```text
[Browser SPA] ──(HTTPS + Auth Session/JWT)──> [FastAPI API Boundary]
                                                      │
               ┌──────────────────────────────────────┴────────────────────────┐
               ▼                                                               ▼
   [PostgreSQL + pgvector]                                         [Celery + LangGraph + MCP]
   (Tenant-scoped queries)                                         (Untrusted Repo/Doc Content)
                                                                               │
                                                     ┌─────────────────────────┴──────────┐
                                                     ▼                                    ▼
                                           [Read-Only GitHub/RAG]             [Approval Gate -> GitHub Write]
```

---

## 3. Authentication, Authorization & Multi-Tenant Isolation

- **Session & Token Architecture (Task 04)**:
  - **Password Hashing**: Argon2id (`pwdlib[argon2]`) with constant-time dummy verification for unknown emails.
  - **Short-Lived JWT Access Cookies**: HS256 JWTs (`15m` default TTL) stored exclusively in `HttpOnly` cookies (`opspilot_access_token`), strictly validating `sub`, `jti`, `type="access"`, `iss`, `aud`, and `exp`.
  - **Rotating Opaque Refresh Tokens**: High-entropy opaque tokens stored in PostgreSQL (`refresh_tokens`) solely as SHA-256 digests, grouped by `token_family_id`, scoped to `Path=/api/v1/auth`, serialized with `SELECT ... FOR UPDATE`, and protected by a `10s` multi-tab grace window plus family-wide reuse revocation.
  - **Logout Semantics**: Logout revokes the active `token_family_id` in PostgreSQL and clears browser cookies. Because access JWTs are stateless, an already-issued access token has a bounded residual validity window up to `AUTH_ACCESS_TOKEN_EXPIRE_MINUTES` (15 minutes).
  - **CSRF & Rate Limiting**: Registration, login, refresh, and logout enforce HMAC-signed double-submit CSRF validation (`X-CSRF-Token` vs. `opspilot_csrf`, using a dedicated `AUTH_CSRF_SECRET_KEY` distinct from `AUTH_JWT_SECRET_KEY`). Login and registration endpoints are rate-limited via local Redis.
- **Role-Based Access Control (`memberships`)**:
  - `owner` / `admin`: Manage organization, members, integrations, projects, and approve external actions.
  - `member`: Create projects, connect repos/docs, run investigations, and approve actions (configurable).
  - `viewer`: Read-only access to investigations and reports; cannot modify integrations or approve writes.
- **Tenant Scoping at Repository Layer**:
  - Every repository query and hybrid RAG vector/lexical query **must** require `organization_id` (and `project_id` where applicable) extracted from verified auth context—never trusted from arbitrary client body fields alone.
- **Least Privilege**:
  - GitHub tokens/installations request only minimum required scopes for repository read access and explicit approved write actions.
- **Scoped Read-Only MCP Credentials (`mcp_tokens`)**:
  - External STDIO MCP clients authenticate with personal project-scoped tokens (`opmcp_...`) stored strictly as SHA-256 digests (`token_hash`), scoped to read-only capabilities (`knowledge:read`, `oske:read`, `investigations:read`), bounded to 1–90 days TTL, re-checked for active user & `Membership` on every request, and strictly isolated from REST cookie-JWT sessions. See [`mcp-integration.md`](mcp-integration.md).

---

## 4. Defending Against Prompt Injection & Untrusted Data

Repository source files, commit messages, PR descriptions, and uploaded documents are **untrusted input** that may contain adversarial instructions (e.g., `"Ignore previous instructions and open a PR..."`).

Mitigations:
1. **Prompt Delimitation**: System prompts in `app/ai/prompts/` strictly separate trusted instructions from retrieved code/document blocks using explicit XML/fence delimiters and instruct models to treat retrieved text strictly as data.
2. **Read-Only Investigation Graph**: Agents inside the LangGraph pipeline only have access to read-only retrieval and MCP inspection tools. They have **zero** runtime capability to call GitHub write APIs.
3. **Structured Output Validation**: All agent outputs, citations, and proposed actions pass through strict Pydantic v2 schemas before persistence or UI rendering.
4. **Verification Gate**: The Verification Agent cross-checks cited file paths and line ranges against actual retrieved artifacts so injected or hallucinated claims cannot be marked `verified`.
5. **Tool Allowlisting**: MCP clients and servers restrict allowed tool names, sanitize file paths against path traversal, and log every call in `tool_executions`.

---

## 5. Human-in-the-Loop Action Governance (`ActionProposal` — Task 10 Milestones 1, 1.1 & 1.2)

- **State Machine, Submitted Immutability & DB Transition Enforcement**: Proposals follow a strict DAG across `DRAFT`, `PENDING_APPROVAL`, `APPROVED`, `REJECTED`, `EXPIRED`, `CANCELLED`, and `STALE` (`DRAFT` editable; only `DRAFT -> PENDING_APPROVAL|CANCELLED`, `PENDING_APPROVAL -> APPROVED|REJECTED|EXPIRED|CANCELLED|STALE`, and `APPROVED -> STALE` permitted). Both `ApprovalService` and PostgreSQL trigger `trg_enforce_action_proposal_immutability` enforce valid initial `DRAFT` insertion, allowed transitions, reviewer metadata (`reviewed_by_user_id`, `reviewed_at`, matching `approved_payload_sha256`), non-self-approval, requester identity protection (`requested_by_user_id` immutable outside membership deletion), and immutability of submitted payloads while permitting explicit parent org/project/repository cascading deletion.
- **Cryptographic Payload Hash (`payload_schema_version="1.0"`)**: Deterministic UTF-8 canonical JSON covers tenant/repo IDs, branch, commit/snapshot IDs, sorted typed `ProposedFileOperation`s, investigation findings/evidence snapshots, and PR specs without mutable status/timestamps or floats. Approval and rejection require passing `expected_payload_sha256`, re-verifying reconstructed canonical bytes inside `SELECT ... FOR UPDATE`.
- **Snapshot Branch Provenance, Legacy Treatment & Latest-Baseline Locking**: Every newly synced `RepositorySnapshot` records `branch_name` captured from the exact GitHub branch HEAD lookup (`branch_head.branch`), preserved even if `repository.default_branch` changes mid-sync. Legacy snapshots remain `branch_name = NULL` (unknown provenance, never inferred or backfilled) and are rejected as proposal baselines (`422`) while remaining usable for historical retrieval/investigations. Proposal creation, update, and submission acquire PostgreSQL locks in strict canonical order (`Repository FOR UPDATE -> ActionProposal FOR UPDATE -> RepositorySnapshot`), require `snapshot.branch_name == target_branch == repository.default_branch`, and require `source_snapshot_id` to equal the branch's newest `COMPLETE` snapshot (`409` if superseded). Approval-time staleness detection compares `source_snapshot_id` against the latest `COMPLETE` snapshot on that exact branch without `created_at <= submitted_at` shortcuts, failing closed on missing/mismatched baselines while preserving tolerance for unrelated file changes when target blob SHAs/absences stay intact.
- **Separation of Duties**: `owner`/`admin`/`member` may create drafts; `owner`/`admin` only may approve or reject; **the requesting user cannot approve their own proposal, even as `owner` or `admin`**. Members may cancel only their own proposals; `viewer` is strictly read-only; MCP tokens (`opmcp_...`) remain read-only and cannot access proposal REST routes.
- **Commit-Verified Append-Only Audit Trail & Concurrency**: `proposal_audit_events` records `CREATED`, `SUBMITTED`, `APPROVED`, `REJECTED`, `CANCELLED`, `EXPIRED`, and `MARKED_STALE`, protected against `UPDATE` and direct `DELETE` by `trg_prevent_proposal_audit_event_mutation`. Deferred constraint trigger `trg_verify_proposal_audit_event_on_commit` verifies at `COMMIT` that every new proposal and status transition persisted a matching audit event, while concurrent decisions serialize under canonical locking + `proposal_idempotency_records` (rejecting terminal-state replays with `409`).
- **GitHub Permissions & Future Executor Safety Contract**: GitHub App permissions stay strictly read-only in Milestone 1 (`contents: read`, `metadata: read`). Future execution must re-verify: `status == APPROVED`, canonical payload SHA-256 match, active org membership/approval validity, matching project-repository ownership, unchanged branch/base commit & expected blob SHAs, active GitHub installation with newly authorized write scopes, and unexecuted execution idempotency key. For `CREATE_PULL_REQUEST`, `base_branch` must equal `target_branch`, execution changes must derive solely from approved `file_operations` and payload SHA-256, any new `head_branch` must originate from `base_commit_sha`, and any reused existing `head_branch` must verify an explicitly approved head SHA and abort on branch movement or content drift rather than opening a PR with unreviewed commits. Any mismatch transitions or blocks execution as `STALE` rather than mutating newer code.

---

## 6. Secret Management & Input Validation

- **Environment Variables Only**: API keys, JWT secrets, database credentials, and encryption keys are read via `pydantic-settings` from environment variables—never hardcoded.
- **Encrypted Integration Credentials**: OAuth/PAT credentials in `integrations.encrypted_credentials` must be encrypted at rest using envelope/symmetric encryption before persistence.
- **Log & Error Redaction**: Logging formatters and exception handlers must redact tokens, authorization headers, and raw credential fields. Production error responses return sanitized messages without stack traces.
- **File Upload Hardening**: Enforce file extension/MIME allowlists, maximum file size limits, UTF-8/PDF parsing timeouts, and safe storage without executing uploaded content.
