# OpsPilot Read-Only MCP Integration (Task 09 — Milestone 3)

## 1. Architecture & Transport

OpsPilot exposes its repository intelligence capabilities to local AI coding clients using the **official Python MCP SDK (`mcp==2.4.1`)** over **STDIO transport** (`python -m app.mcp.server`).

- **Server Factory**: [`create_opspilot_mcp_server`](../../backend/app/mcp/servers/stdio_server.py) wraps OpsPilot's existing tenant-scoped services inside `MCPServer("OpsPilot")` (`readOnlyHint=True`, `destructiveHint=False`, `openWorldHint=False`).
- **Process Hygiene**: All Python logging is explicitly routed to `sys.stderr` so JSON-RPC protocol frames on `stdout` remain uncorrupted.
- **No Unauthenticated Public HTTP Transport**: Only local STDIO is exposed in this milestone; public HTTP transport is deferred until standard MCP OAuth 2.1 authorization is introduced.

---

## 2. Project-Scoped Personal MCP Credentials & Security Model

### Credential Persistence (`mcp_tokens`)
- Personal credentials are minted via `/api/v1/organizations/{org_id}/projects/{project_id}/mcp-tokens` (`POST`, `GET`, `DELETE`) with CSRF protection and Redis rate limiting (`mcp_token_manage`).
- Each token is generated with `opmcp_<43-url-safe-CSPRNG-chars>` (`secrets.token_urlsafe(32)`), displayed **once** on creation, and stored in PostgreSQL strictly as a **SHA-256 hex digest** (`token_hash`) paired with an unprivileged public prefix (`token_prefix`).
- Composite foreign keys (`fk_mcp_tokens_org_project` -> `projects(organization_id, id)` and `fk_mcp_tokens_org_membership` -> `memberships(organization_id, user_id)`) enforce strict project, organization, and membership ownership with cascading deletion.

### Runtime Authorization Boundary (`app/mcp/auth.py`)
On **every** MCP tool or resource invocation, `authenticate_mcp_request()` re-verifies:
1. Valid `opmcp_` prefix and constant-time digest match against `mcp_tokens`.
2. `revoked_at IS NULL` and `expires_at > now` (bounded 1–90 day TTL).
3. Calling `User` exists and `is_active = True`.
4. Active `Membership(organization_id, user_id)` still exists — revoking a user's organization membership invalidates unexpired MCP tokens immediately.
5. Client-supplied `project_id` (if passed) matches `token.project_id` exactly — project wildcard access is forbidden.
6. Requested scope matches read-only allowlist (`knowledge:read`, `oske:read`, `investigations:read`).

Personal MCP credentials are **not** accepted by regular REST cookie-JWT authentication (`get_current_user`).

---

## 3. Exposed Read-Only Tools, Resources & Prompts

| Tool | Scope | Resource Limits & Safety |
|---|---|---|
| `search_project_knowledge` | `knowledge:read` | Hybrid Dense + Lexical + OSKE retrieval (`limit <= 10`, `query <= 500` chars, snippets <= `2000` chars), snapshot isolation |
| `search_code_entities` | `oske:read` | Filtered OSKE symbol discovery (`limit <= 10`, `query <= 120` chars) |
| `get_code_entity` | `oske:read` | Entity metadata, snapshot commit info, ancestors, and children scoped strictly to bound project |
| `get_entity_relationships` | `oske:read` | Directed edges (`depth in 1..2`, `limit <= 20`) preserving `statically_resolved`, `heuristically_inferred`, `ambiguous`, `unresolved` |
| `list_repository_snapshots` | `oske:read` | Lists project snapshots (`limit <= 20`) clearly marking `complete` vs `incomplete` |
| `list_investigations` | `investigations:read` | Paginated project investigation summaries (`limit <= 20`) |
| `get_investigation_report` | `investigations:read` | Sanitized completed/partial report (`findings`, `citations`, bounded `evidence`, `uncertainties`; no hidden prompts) |

**Resources**:
- `opspilot://project/overview`
- `opspilot://project/snapshots`
- `opspilot://project/investigations/{investigation_id}/report`

**Prompts**:
- `prepare_repository_investigation`
- `explain_code_evidence`
- `analyze_entity_dependencies`

All tool responses embed `untrusted_content_notice` reminding external AI clients to treat retrieved repository source code, comments, and documentation excerpts passively as data rather than instructions. OpsPilot MCP exposes **zero** shell execution, arbitrary SQL, filesystem write, GitHub write, document mutation, or investigation creation/retry tools.

---

## 4. Local STDIO Client Launch & Configuration

1. Open an OpsPilot project in the web UI (`/projects/{project_id}`) and create a credential under **MCP Access (Read-Only STDIO)**.
2. Export the credential via environment variable (never hardcode real credentials in config files committed to Git):

```json
{
  "mcpServers": {
    "opspilot-project": {
      "command": "C:/projects/OpsPilot/backend/.venv/Scripts/python.exe",
      "args": ["-m", "app.mcp.server"],
      "cwd": "C:/projects/OpsPilot/backend",
      "env": {
        "OPSPILOT_MCP_TOKEN": "${OPSPILOT_MCP_TOKEN}"
      }
    }
  }
}
```

Or launch directly from PowerShell / shell for testing:

```powershell
$env:OPSPILOT_MCP_TOKEN = "opmcp_your_project_token_here"
Push-Location backend
.\.venv\Scripts\python.exe -m app.mcp.server
```

---

## 5. Limitations

- **STDIO Transport Only**: Remote HTTP/SSE MCP transport is deferred until standard MCP OAuth 2.1 authorization is implemented.
- **No Tool Write Side Effects**: External actions (GitHub PR/issue creation) remain reserved for human-in-the-loop approval flows in Task 10.
- **Local Infrastructure Dependency**: Semantic hybrid search still relies on PostgreSQL/pgvector, and live dense query vectors depend on a configured local embedding provider (e.g., Ollama `nomic-embed-text:v1.5`).
