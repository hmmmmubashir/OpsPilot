# OpsPilot Frontend Architecture & Design System

## 1. Design Philosophy & Aesthetic Direction

OpsPilot is a technical developer SaaS platform inspired by **Linear**, modern observability dashboards, and focused AI investigation workspaces.

Core design principles:
- **High information clarity, low visual noise**: Prioritize legible code references, evidence links, and status indicators over decorative clutter.
- **Restrained motion**: Use **Framer Motion** purposefully for drawer transitions, panel reveals, and step status changes—never distracting animations.
- **Incremental co-development**: Every backend feature ships alongside its real frontend workflow. No fabricated live metrics, fake agent streams, or static placeholder dashboards in completed features.
- **Universal UI states**: Every data-driven view implements explicit **loading** (skeletons), **empty**, **error** (actionable retry), and **success** states.

---

## 2. Design System Foundations

### Typography
- **UI Sans**: Clean geometric/grotesque sans-serif (`Inter` / system UI fallback) with tight tracking on headings and clear hierarchy (`h1` page title, `h2` section headers, `sm` metadata labels).
- **Monospace**: `JetBrains Mono` / monospace fallback for file paths, line ranges (`src/auth/service.ts:42-68`), commit SHAs, tool names, and JSON payloads.

### Color Palette & Surface Hierarchy
- **Dark-first workspace** (with optional theme token support via CSS variables for shadcn/ui):
  - Base canvas (`slate-950`), elevated cards/panels (`slate-900`), subtle borders (`slate-800`), primary text (`slate-100`), secondary metadata (`slate-400`).
  - **Brand / Interactive Accent**: Crisp sky/indigo accent for active states and primary CTAs.
  - **Semantic Status Tokens**:
    - Emerald: Verified / healthy / approved / completed.
    - Amber: Warning / needs verification / pending approval.
    - Rose: Error / failed / rejected / high-severity issue.
    - Sky/Violet: In-progress agent execution / active SSE stream.

### Spacing, Layout & Components
- **Consistent 4px/8px spacing scale**, generous panel padding, and clear visual separation between navigation, workspace list, and detail inspectors.
- **Component Primitives (`shadcn/ui` + `Lucide React`)**:
  - Buttons (primary, secondary, ghost, destructive with loading/disabled states).
  - Forms (accessible labels, inline validation errors, React-friendly controlled inputs).
  - Tables (sortable/filterable lists for history, repositories, approvals, and tool logs).
  - Cards & Badges (status pills, evidence tags, confidence indicators).
  - Dialogs & Drawers (confirmation modals for destructive or approval-gated actions, slide-over code/document inspectors).
  - Navigation (collapsible left sidebar for workspace/project context + top breadcrumb header).
  - Notifications (non-intrusive toasts for async indexing, SSE errors, and approval confirmations).
  - Charts (**Recharts**) for evaluation trends, token usage, latency, and investigation outcomes.

---

## 3. Major Product Screens

1. **Overview Dashboard**: Workspace summary and quick navigation (`Recharts` evaluation trend charts remain pending persisted evaluation analytics).
2. **Repository Explorer**: Connected GitHub repositories, sync status, indexed file tree, commit metadata, and uploaded technical documents management.
3. **Investigation Workspace *(Signature Interface)***:
   - Query/investigation composer and source/snapshot scope selectors.
   - Live **SSE** progress header (`Last-Event-ID` + `2.5s` polling fallback) and stage timeline.
   - Tabbed/split-pane **Findings & Evidence Inspector** displaying:
     - Structured findings with verification badges (`SUPPORTED`, `PARTIALLY SUPPORTED`, `UNSUPPORTED`, `CONTRADICTED`).
     - Clickable `[E#]` source code and documentation citations with snippet preview and line numbers.
     - Raw Canonical Markdown report view and retry diagnostics for eligible failures.
4. **Agent Execution Visualizer**: Step-by-step timeline (`request_validator` -> `planner` -> `researcher` -> `hypothesis_analyst` -> `evidence_verifier` -> `report_composer`), step counts, durations, and sanitized status events (see Section 5).
5. **Investigation History**: Searchable/filterable archive of past investigations with report/evidence replay inspection.
6. **Approval Centre *(Task 10 — Milestones 1–2 Implemented)* **: Functional workspace (`ApprovalsPage.tsx`, `CreateProposalDialog`, `ProposalDetailPanel`, `ExecutionSection`, `ProposalStatusBadge`) supporting draft creation/submission, status/project filtering, file operation diffs & counts, linked investigation `[E#]` evidence, cryptographic SHA-256 verification status, separation-of-duties / RBAC guards, hash-bound approve/reject confirmation dialogs, controlled execution confirmation dialogs, live polling stage tracker, branch/commit/PR links, cancel/retry/`NEEDS_RECONCILIATION` recovery, and chronological `proposal_audit_events` + `action_execution_audit_events` timelines.
7. **Integrations**: GitHub App connection configuration, installation status, and repository linking.
8. **Settings**: User profile, organization & member management, project configuration, and personal read-only MCP tokens (`MCPAccessPanel`).

---

## 4. Technical Frontend Architecture

```text
frontend/src/
├── components/   # Reusable UI primitives (shadcn/ui), layout shells, empty/error states
├── features/     # Domain modules (auth, projects, repositories, investigations, approvals)
├── pages/        # Route-level page compositions
├── hooks/        # Shared hooks (useInvestigationStream SSE hook, debounce, etc.)
├── services/     # Typed REST clients built on apiClient (never call fetch in components)
├── stores/       # Minimal Zustand client state (active workspace/project ID, UI sidebar/panel state)
├── types/        # Shared TypeScript interfaces matching backend Pydantic schemas
└── lib/          # env.ts, formatting utilities, className helpers
```

### State & Data Fetching Rules
- **Server State (`TanStack Query`)**: All REST API data (projects, repos, documents, investigations, approvals, evaluation metrics) is cached, invalidated, and refetched via TanStack Query using tenant- and project-scoped keys (for investigations: `["organizations", orgId, "projects", projectId, "investigations", ...]`).
- **Live Streaming (`EventSource` / SSE)**: `useInvestigationStream` streams `investigation_events` over credentialed `EventSource`, deduplicates events by `sequence_no`, invalidates affected TanStack Query caches incrementally, closes cleanly on terminal status, and automatically falls back to `2.5s` TanStack Query polling on repeated stream failures.
- **Client UI State (`Zustand`)**: Reserved strictly for cross-route client preferences (`useWorkspaceStore` active organization ID; `useInvestigationStore` per-organization `selectedProjectByOrg`), never duplicating authorization state or caching secrets.
- **Strict TypeScript**: `"strict": true`, zero unjustified `any`, and typed `ApiClientError` handling across all `src/services/` modules.

---

## 5. Investigation Workspace Components (Task 09 — Milestone 2)

- **Routes (`src/router.tsx`)**: `/investigations`, `/projects/:projectId/investigations`, `/projects/:projectId/investigations/:investigationId`, plus live project summary card and CTA on `ProjectDetailPage`.
- **Workspace & Detail Modules (`src/features/investigations/`)**:
  - `NewInvestigationCard`: Question validation (3–2,000 chars), example prompts, project/repository/`source_scope` selectors, `COMPLETE`-only `RepositorySnapshot` pinning, duplicate-submission protection, and read-only viewer guard.
  - `InvestigationListCard`: Paginated investigation list with server-driven status filtering (`queued`, `running`, `completed`, `partial`, `failed`), scope/commit tags, duration, finding/evidence counts, and loading/empty/error states.
  - `InvestigationTimeline`: 6-stage deterministic progress tracker (`request_validator` → `planner` → `researcher` → `hypothesis_analyst` → `evidence_verifier` → `report_composer`), stream connection badge (`Live SSE stream`, `Reconnecting stream...`, `Live polling fallback`, terminal state), and collapsible deduplicated event log.
  - `InvestigationReportView` & `EvidenceExplorer`: Tiered verification cards (`SUPPORTED`, `PARTIALLY SUPPORTED`, `UNSUPPORTED`/`CONTRADICTED`), clickable `[E#]` citation cross-linking, Raw Canonical Markdown toggle, snippet expand/collapse, Ref/Path clipboard copy, provenance metadata, and `FailureRetryBanner` honoring backend `retryable` + RBAC.


---

## 6. Approval Governance & Execution Workspace (Task 10 — Milestones 1–2)

- **Route & Query Layer (`src/pages/ApprovalsPage.tsx`, `src/services/approvalService.ts`, `src/hooks/useApprovals.ts`)**: Uses tenant-scoped query keys (`["organizations", orgId, "proposals", ...]`) synced with `useWorkspaceStore` and `useCurrentUser` (for client-side separation-of-duties visibility hints backed by authoritative backend RBAC), plus execution status polling (`useProposalDetail` / `useProposalExecution` at `2.5s` while `QUEUED` or `RUNNING`) and `ExecutionStatusBadge` indicators in the list view.
- **Interactive Modules (`src/features/approvals/`)**:
  - `CreateProposalDialog`: Role-gated (`owner`/`admin`/`member`) creation & immediate optional submission across `CREATE_FILE`, `MODIFY_FILE`, `DELETE_FILE`, and `CREATE_PULL_REQUEST`, inspecting active sync state (`useRepositorySyncJobs` + `index_status`) and newest branch snapshot regardless of status, displaying snapshot branch provenance, commit, and freshness (`Latest eligible`, `Incomplete`, `Incomplete newer`, `Sync in progress`, `Superseded (Stale)`, `Unknown branch (Legacy)`, `Wrong branch`), blocking submission on ineligible, incomplete, or syncing baselines, and locking `target_branch` to the repository default branch.
  - `ProposalDetailPanel` & `ExecutionSection`: Inspects typed diffs/content, `+added/~modified/-deleted` counts, snapshot branch/commit provenance, freshness/eligibility badge with regeneration/retry warnings and disabled Submit/Approve controls on ineligible baselines, `SHA-256 Verified` vs `Integrity Mismatch` status, confirmation dialogs binding `expected_payload_sha256`, controlled execution confirmation modal (repository, target branch, base commit SHA, SHA-256 hash, operation counts, and non-default branch + PR safety guarantee), 7-stage execution progress tracker (`QUEUED` through `COMPLETED`), resulting branch/commit/PR links, `Cancel Queued Execution`, `Resume & Reconcile` / `Retry Execution` controls with `NEEDS_RECONCILIATION` alerts, and chronological `proposal_audit_events` + `action_execution_audit_events` histories.
