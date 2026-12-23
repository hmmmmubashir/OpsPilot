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

1. **Overview Dashboard**: Project health summary, recent investigations, indexing status, pending approvals count, and evaluation telemetry charts.
2. **Repository Explorer**: Connected GitHub repositories, sync status, indexed file tree, commit metadata, and uploaded technical documents management.
3. **Investigation Workspace *(Signature Interface)***:
   - Query/investigation composer and conversational context.
   - Live **SSE** progress header and active agent indicator.
   - Tabbed/split-pane **Findings & Evidence Inspector** displaying:
     - Structured findings with verification badges.
     - Clickable source code references (file path + line numbers + snippet).
     - Retrieved documentation passages.
     - Proposed GitHub actions with quick link to review/approve.
4. **Agent Execution Visualizer**: Step-by-step timeline/graph of LangGraph agent runs (`Planner` -> `Repository` / `Documentation` -> `Bug Investigator` -> `Verification` -> `Report`), tool calls, durations, and token usage.
5. **Investigation History**: Searchable/filterable archive of past investigations with full replay inspection.
6. **Approval Centre**: Dedicated queue of `pending`, `approved`, `rejected`, and `executed` external write proposals showing exact target repo, diff/payload preview, and linked evidence before explicit human sign-off.
7. **Integrations**: GitHub connection configuration, installation/token status, and repository linking.
8. **Settings**: User profile, organization & member management, project configuration, and LLM/evaluation preferences.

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
