# ADR-0007: GitHub App Two-Stage PKCE Integration, Token Caching & Repository Retention

- **Status**: Accepted (Task 06 — Milestone 1)
- **Date**: 2026-12-20

---

## 1. Context

OpsPilot needs read-only access to private and public GitHub repositories so teams can connect GitHub accounts/organizations, browse repositories, and link them to OpsPilot projects without spending money or introducing security vulnerabilities.

GitHub OAuth Apps require the broad `repo` scope to read private repository code, which also grants write access. In contrast, a **GitHub App** enforces fine-grained permissions (`Metadata: Read-only`, `Contents: Read-only`) at GitHub's authorization layer and issues short-lived installation access tokens.

---

## 2. Decisions

### 2.1 Two-Stage GitHub App Installation + PKCE OAuth Flow
We disable GitHub's *"Request user authorization (OAuth) during installation"* toggle and orchestrate two separate verified stages:
1. **Stage 1 (`installation-callback`)**:
   - Triggered by `POST /api/v1/organizations/{org_id}/integrations/github/authorize` (CSRF + `owner`/`admin` verified), creating a single-use Redis `install_state` bound to `(user_id, organization_id)`.
   - Handles `setup_action=request` explicitly without creating an active integration while an external GitHub org admin's approval is pending.
2. **Stage 2 (`oauth-callback` with PKCE S256)**:
   - Consumes `install_state`, re-verifies OpsPilot membership/role, generates a separate `oauth_state` + PKCE `code_verifier`/`S256` challenge in Redis, and redirects to `https://github.com/login/oauth/authorize`.
   - Exchanges the authorization `code` + `code_verifier` for an ephemeral user token (never stored in PostgreSQL or Redis), calls `GET /user/installations` to verify the user actually has access to the returned `installation_id`, independently inspects `GET /app/installations/{installation_id}` with an RS256 App JWT, checks required read permissions & suspension state, and stores only installation metadata in `integrations`.

### 2.2 Multiple Installations & Composite Tenant Foreign Keys
- `integrations` allows multiple GitHub installations per OpsPilot organization via `UNIQUE (organization_id, provider, installation_id)` and exposes `UNIQUE (organization_id, id)`.
- `repositories` enforces:
  - `(organization_id, project_id) REFERENCES projects(organization_id, id) ON DELETE CASCADE`
  - `(organization_id, integration_id) REFERENCES integrations(organization_id, id) ON DELETE SET NULL (integration_id)` (PostgreSQL 16 column-specific `SET NULL` preserves `organization_id NOT NULL` and retains project repository associations when an installation is disconnected).

### 2.3 Ephemeral Installation Tokens & AES-256-GCM Redis Caching
- No GitHub installation tokens or user OAuth tokens are persisted in PostgreSQL.
- `GitHubTokenService` mints short-lived read-only installation tokens (`contents: read`, `metadata: read`) by default using the backend RSA private key, encrypts cached org-wide read-only tokens in Redis using versioned **AES-256-GCM** (`app/core/crypto.py`) with AAD `org:{organization_id}:integration:{integration_id}`, expires cache entries 5 minutes before GitHub token expiry, uses a safe owner-checked Lua script for Redis lock release, and falls back gracefully to uncached minting if Redis is unavailable.
- For **Task 10 Milestone 2 controlled execution**, `GitHubTokenService` accepts explicit `repository_ids` and write `permissions` (`contents: write`, `pull_requests: write`, `metadata: read`), bypassing the shared read-only Redis cache whenever scoped write permissions or repository subsets are requested so elevated execution credentials are never cached or shared with sync/discovery flows.

---

## 3. Repository Removal & Data Retention Policy (Task 07+ Contract)

Disconnecting an organization **integration** (`DELETE /organizations/{org_id}/integrations/{integration_id}`) preserves linked `repositories` rows (`integration_id` set to `NULL`) so reconnecting an installation does not destroy project workspace history.

By contrast, explicitly **unlinking/removing a repository** from a project (`DELETE /organizations/{org_id}/projects/{project_id}/repositories/{repo_id}` in Milestone 2+) **permanently deletes access to that repository's ingested private code**. When Task 07 introduces `documents` and `document_chunks` (`pgvector` embeddings + `tsvector`), the schema and cleanup pipeline **must enforce**:
1. **Hard-delete ingested source content on repository unlink**:
   - `documents` (with `source_type = 'repo_file'`) and all child `document_chunks` (raw code text, symbol names, `pgvector` embeddings, and lexical search vectors) referencing `(organization_id, repository_id)` must use `ON DELETE CASCADE` (or an immediate synchronous/transactional delete + background blob cleanup), ensuring zero private repository source code or searchable embeddings remain inaccessible in PostgreSQL after unlinking.
   - Uploaded standalone documentation (`source_type = 'uploaded_doc'`, `repository_id IS NULL`) remains owned by the project and unaffected.
2. **Auditability & investigation history retention**:
   - Past `investigations`, `agent_runs`, `findings`, and `action_logs` remain project-owned (`repository_id` optional/nullable `ON DELETE SET NULL` where referenced) so teams keep an audit trail of completed diagnostic summaries without storing bulk private repository code corpora. Any future snippet snapshots captured in `findings` should obey organization retention/purge controls (`DELETE /projects/{id}` / `DELETE /organizations/{id}` cascades everything unconditionally).
