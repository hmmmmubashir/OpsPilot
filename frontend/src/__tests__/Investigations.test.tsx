import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MotionConfig } from "framer-motion";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ProtectedRoute } from "@/components/auth/ProtectedRoute";
import { AppShell } from "@/components/layout/AppShell";
import { InvestigationDetailPage } from "@/pages/InvestigationDetailPage";
import { InvestigationsPage } from "@/pages/InvestigationsPage";
import { ProjectDetailPage } from "@/pages/ProjectDetailPage";
import * as approvalService from "@/services/approvalService";
import * as authService from "@/services/authService";
import * as documentService from "@/services/documentService";
import * as ingestionService from "@/services/ingestionService";
import * as investigationService from "@/services/investigationService";
import * as organizationService from "@/services/organizationService";
import * as projectService from "@/services/projectService";
import * as repositoryService from "@/services/repositoryService";
import { useInvestigationStore } from "@/stores/useInvestigationStore";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import type { AuthenticatedUser } from "@/types/auth";
import type {
  Investigation,
  InvestigationAgentStep,
  InvestigationEvidenceItem,
  InvestigationProgressEvent,
  InvestigationReportResponse,
  InvestigationStepsResponse,
  RepositorySnapshotSummary,
} from "@/types/investigation";
import type { OrganizationSummary } from "@/types/organization";
import type { Project } from "@/types/project";
import type { Repository } from "@/types/repository";

const ORG_A_ID = "11111111-1111-1111-1111-111111111111";
const ORG_B_ID = "22222222-2222-2222-2222-222222222222";
const PROJ_A_ID = "33333333-3333-3333-3333-333333333333";
const PROJ_B_ID = "44444444-4444-4444-4444-444444444444";
const REPO_A_ID = "55555555-5555-5555-5555-555555555555";
const INTEG_A_ID = "66666666-6666-6666-6666-666666666666";
const SNAP_COMPLETE_ID = "77777777-7777-7777-7777-777777777771";
const SNAP_INCOMPLETE_ID = "77777777-7777-7777-7777-777777777772";
const INV_1_ID = "88888888-8888-8888-8888-888888888881";
const INV_2_ID = "88888888-8888-8888-8888-888888888882";

const USER: AuthenticatedUser = {
  id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
  email: "architect@opspilot.dev",
  full_name: "Lead Architect",
  is_active: true,
  created_at: "2026-12-01T00:00:00Z",
  organizations: [
    {
      organization_id: ORG_A_ID,
      organization_name: "Acme Engineering",
      organization_slug: "acme-engineering",
      role: "owner",
    },
    {
      organization_id: ORG_B_ID,
      organization_name: "Beta Observer",
      organization_slug: "beta-observer",
      role: "viewer",
    },
  ],
};

const ORGS: OrganizationSummary[] = [
  {
    id: ORG_A_ID,
    name: "Acme Engineering",
    slug: "acme-engineering",
    role: "owner",
    project_count: 1,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  },
  {
    id: ORG_B_ID,
    name: "Beta Observer",
    slug: "beta-observer",
    role: "viewer",
    project_count: 1,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  },
];

const PROJECT_A: Project = {
  id: PROJ_A_ID,
  organization_id: ORG_A_ID,
  name: "Core Platform",
  slug: "core-platform",
  description: "Primary backend services",
  status: "active",
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
};

const PROJECT_B: Project = {
  id: PROJ_B_ID,
  organization_id: ORG_B_ID,
  name: "Beta Telemetry",
  slug: "beta-telemetry",
  description: "Read-only observer project",
  status: "active",
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
};

const REPO_A: Repository = {
  id: REPO_A_ID,
  organization_id: ORG_A_ID,
  project_id: PROJ_A_ID,
  integration_id: INTEG_A_ID,
  connected_by_user_id: USER.id,
  github_repo_id: 101,
  owner_name: "acme-gh",
  repo_name: "api-gateway",
  full_name: "acme-gh/api-gateway",
  default_branch: "main",
  is_private: true,
  html_url: "https://github.com/acme-gh/api-gateway",
  description: "Edge gateway proxy",
  index_status: "ready",
  last_indexed_commit_sha: "abc1234567890def",
  last_synced_at: "2026-12-20T11:30:00Z",
  created_at: "2026-12-20T11:00:00Z",
  updated_at: "2026-12-20T11:30:00Z",
};

const SNAPSHOTS: RepositorySnapshotSummary[] = [
  {
    id: SNAP_COMPLETE_ID,
    organization_id: ORG_A_ID,
    project_id: PROJ_A_ID,
    repository_id: REPO_A_ID,
    branch_name: "main",
    commit_sha: "abc1234567890def",
    tree_sha: "tree111",
    status: "complete",
    file_count: 42,
    expected_file_count: 42,
    created_at: "2026-12-20T11:30:00Z",
  },
  {
    id: SNAP_INCOMPLETE_ID,
    organization_id: ORG_A_ID,
    project_id: PROJ_A_ID,
    repository_id: REPO_A_ID,
    branch_name: "main",
    commit_sha: "def9876543210abc",
    tree_sha: "tree222",
    status: "incomplete",
    file_count: 10,
    expected_file_count: 42,
    created_at: "2026-12-21T11:30:00Z",
  },
];

function makeInvestigation(overrides: Partial<Investigation> = {}): Investigation {
  return {
    id: INV_1_ID,
    organization_id: ORG_A_ID,
    project_id: PROJ_A_ID,
    repository_id: REPO_A_ID,
    snapshot_id: null,
    resolved_snapshot_id: SNAP_COMPLETE_ID,
    resolved_commit_sha: "abc1234567890def",
    created_by_user_id: USER.id,
    question: "Why is verify_request returning 401 on refreshed tokens?",
    source_scope: "all",
    status: "completed",
    current_stage: "report_composer",
    evidence_count: 2,
    finding_count: 3,
    supported_finding_count: 1,
    duration_ms: 4200,
    retryable: false,
    job_id: "99999999-9999-9999-9999-999999999991",
    job_status: "completed",
    attempt_count: 1,
    max_attempts: 2,
    error_code: null,
    error_message: null,
    execution_metadata: { iteration_count: 1 },
    warnings: [],
    started_at: "2026-12-23T10:00:00Z",
    completed_at: "2026-12-23T10:00:04.2Z",
    created_at: "2026-12-23T09:59:58Z",
    updated_at: "2026-12-23T10:00:04.2Z",
    ...overrides,
  };
}

function makeEvidence(): InvestigationEvidenceItem[] {
  return [
    {
      id: "ev-1",
      evidence_ref: "E1",
      document_id: "doc-1",
      document_version_id: "ver-1",
      document_chunk_id: "chunk-1",
      repository_id: REPO_A_ID,
      repository_snapshot_id: SNAP_COMPLETE_ID,
      file_path: "backend/app/auth/jwt.py",
      source_type: "repo_file",
      language: "Python",
      start_line: 42,
      end_line: 58,
      commit_sha: "abc1234567890def",
      git_blob_sha: "blob111",
      excerpt: "def verify_request(token: str):\n    if token_type != 'access':\n        raise InvalidTokenError()",
      rrf_score: 0.91,
      retrieval_lanes: ["dense", "lexical"],
    },
    {
      id: "ev-2",
      evidence_ref: "E2",
      document_id: "doc-2",
      document_version_id: "ver-2",
      document_chunk_id: "chunk-2",
      repository_id: null,
      repository_snapshot_id: null,
      file_path: "auth-runbook.md",
      source_type: "uploaded_doc",
      language: "Markdown",
      start_line: 12,
      end_line: 20,
      commit_sha: null,
      git_blob_sha: null,
      excerpt: "Clients must include CSRF headers on /auth/refresh.",
      rrf_score: 0.84,
      retrieval_lanes: ["dense"],
    },
  ];
}

function makeReport(inv: Investigation): InvestigationReportResponse {
  const evidence = makeEvidence();
  const steps: InvestigationAgentStep[] = [
    {
      id: "step-1",
      step_order: 1,
      agent_name: "request_validator",
      iteration_number: 1,
      status: "completed",
      summary: "Validated tenant scope and pinned snapshot abc1234.",
      tool_calls_count: 0,
      prompt_tokens: 0,
      completion_tokens: 0,
      duration_ms: 12,
      warnings: [],
      created_at: "2026-12-23T10:00:00Z",
    },
    {
      id: "step-2",
      step_order: 2,
      agent_name: "report_composer",
      iteration_number: 1,
      status: "completed",
      summary: "Compiled final verified report.",
      tool_calls_count: 0,
      prompt_tokens: 210,
      completion_tokens: 140,
      duration_ms: 520,
      warnings: [],
      created_at: "2026-12-23T10:00:04Z",
    },
  ];
  return {
    investigation: inv,
    executive_summary:
      "verify_request rejects tokens without token_type == 'access' in jwt.py.",
    reasoning_summary: "Synthesized across 2 evidence items with deterministic citation checking.",
    final_report_md: "# OpsPilot Investigation Report\n\n- Verified finding citing [E1].",
    plan: {
      problem_summary: "Trace token rejection inside verify_request",
      search_queries: [{ query: "verify_request token_type", source_scope: "code" }],
    },
    findings: [
      {
        id: "f-unsupported",
        finding_order: 3,
        title: "Speculative Redis cluster split",
        finding_type: "hypothesis",
        support_status: "unsupported",
        severity: "low",
        confidence_score: 0.2,
        statement: "No logs indicate Redis failover occurred.",
        observed_facts: [],
        inferred_explanations: ["Hypothesis lacked supporting logs."],
        verification_notes: "Demoted due to missing citations.",
        citations: [],
      },
      {
        id: "f-supported",
        finding_order: 1,
        title: "Token type mismatch check rejects refresh token misuse",
        finding_type: "verified_finding",
        support_status: "supported",
        severity: "high",
        confidence_score: 0.94,
        statement: "verify_request raises InvalidTokenError when token_type is not 'access' [E1].",
        observed_facts: ["verify_request enforces token_type == 'access' at lines 42-58."],
        inferred_explanations: ["Callers passing refresh payloads fail authentication."],
        verification_notes: "Directly verified against E1.",
        citations: [
          {
            evidence_ref: "E1",
            evidence_item_id: "ev-1",
            chunk_id: "chunk-1",
            document_id: "doc-1",
            document_version_id: "ver-1",
            repository_id: REPO_A_ID,
            repository_snapshot_id: SNAP_COMPLETE_ID,
            file_path: "backend/app/auth/jwt.py",
            source_type: "repo_file",
            language: "Python",
            start_line: 42,
            end_line: 58,
            commit_sha: "abc1234567890def",
            git_blob_sha: "blob111",
            relevance_note: "Contains token_type enforcement",
          },
        ],
      },
      {
        id: "f-partial",
        finding_order: 2,
        title: "Refresh CSRF header documentation alignment",
        finding_type: "inference",
        support_status: "partially_supported",
        severity: "medium",
        confidence_score: 0.65,
        statement: "Runbook requires CSRF headers on refresh calls [E2].",
        observed_facts: ["Documented requirement in auth-runbook.md [E2]."],
        inferred_explanations: ["Missing CSRF triggers 403 prior to refresh."],
        verification_notes: "Code handler not fetched in the same pass.",
        citations: [
          {
            evidence_ref: "E2",
            evidence_item_id: "ev-2",
            chunk_id: "chunk-2",
            document_id: "doc-2",
            document_version_id: "ver-2",
            repository_id: null,
            repository_snapshot_id: null,
            file_path: "auth-runbook.md",
            source_type: "uploaded_doc",
            language: "Markdown",
            start_line: 12,
            end_line: 20,
            commit_sha: null,
            git_blob_sha: null,
            relevance_note: "CSRF runbook entry",
          },
        ],
      },
    ],
    evidence,
    agent_steps: steps,
    uncertainties: ["Client request trace headers were not uploaded."],
    warnings: [],
  };
}

class MockEventSource {
  static instances: MockEventSource[] = [];
  url: string;
  withCredentials: boolean;
  listeners: Record<string, Array<(ev: MessageEvent) => void>> = {};
  onerror: ((ev: Event) => void) | null = null;
  closed = false;

  constructor(url: string, init?: EventSourceInit) {
    this.url = url;
    this.withCredentials = Boolean(init?.withCredentials);
    MockEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: (ev: MessageEvent) => void) {
    if (!this.listeners[type]) {
      this.listeners[type] = [];
    }
    this.listeners[type].push(listener);
  }

  close() {
    this.closed = true;
  }

  emit(type: string, payload: unknown) {
    const handlers = this.listeners[type] ?? [];
    const ev = new MessageEvent(type, { data: JSON.stringify(payload) });
    for (const h of handlers) {
      h(ev);
    }
  }

  triggerError() {
    if (this.onerror) {
      this.onerror(new Event("error"));
    }
  }
}

function TestInvestigationsApp({ initialEntries }: { initialEntries: string[] }) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, refetchOnWindowFocus: false },
    },
  });

  return (
    <QueryClientProvider client={queryClient}>
      <MotionConfig reducedMotion="user">
        <MemoryRouter initialEntries={initialEntries}>
          <Routes>
            <Route path="/login" element={<div>Login View</div>} />
            <Route element={<ProtectedRoute />}>
              <Route element={<AppShell />}>
                <Route path="/projects" element={<div>Projects List</div>} />
                <Route path="/projects/:projectId" element={<ProjectDetailPage />} />
                <Route
                  path="/projects/:projectId/investigations"
                  element={<InvestigationsPage />}
                />
                <Route
                  path="/projects/:projectId/investigations/:investigationId"
                  element={<InvestigationDetailPage />}
                />
                <Route path="/investigations" element={<InvestigationsPage />} />
              </Route>
            </Route>
          </Routes>
        </MemoryRouter>
      </MotionConfig>
    </QueryClientProvider>
  );
}

describe("Task 09 Milestone 2 Frontend Investigation Workspace & Live Progress", () => {
  const originalEventSource = globalThis.EventSource;

  beforeEach(() => {
    vi.restoreAllMocks();
    useWorkspaceStore.getState().clearActiveOrganization();
    useWorkspaceStore.getState().setActiveOrganizationId(ORG_A_ID);
    useInvestigationStore.getState().clearForOrg(ORG_A_ID);
    useInvestigationStore.getState().clearForOrg(ORG_B_ID);
    MockEventSource.instances = [];

    vi.spyOn(authService, "fetchCsrfToken").mockResolvedValue({ csrf_token: "test-csrf" });
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(USER);
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(ORGS);
    vi.spyOn(projectService, "listProjects").mockImplementation(async (orgId) => {
      if (orgId === ORG_A_ID) {
        return { items: [PROJECT_A], total: 1, limit: 100, offset: 0 };
      }
      return { items: [PROJECT_B], total: 1, limit: 100, offset: 0 };
    });
    vi.spyOn(projectService, "getProject").mockResolvedValue(PROJECT_A);
    vi.spyOn(approvalService, "listProjectProposals").mockResolvedValue({
      items: [],
      total: 0,
      limit: 20,
      offset: 0,
    });
    vi.spyOn(repositoryService, "listProjectRepositories").mockResolvedValue({
      items: [REPO_A],
      total: 1,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(investigationService, "listRepositorySnapshots").mockResolvedValue({
      items: SNAPSHOTS,
      total: SNAPSHOTS.length,
      limit: 25,
      offset: 0,
    });
    vi.spyOn(ingestionService, "listProjectIngestionJobs").mockResolvedValue({
      items: [],
      total: 0,
      limit: 20,
      offset: 0,
    });
    vi.spyOn(documentService, "listProjectDocuments").mockResolvedValue({
      items: [],
      total: 0,
      limit: 20,
      offset: 0,
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    globalThis.EventSource = originalEventSource;
  });

  it("validates questions, pins complete snapshots only, prevents double submit, and starts an investigation", async () => {
    let resolveStart!: (val: Investigation) => void;
    const queuedInv = makeInvestigation({ status: "queued", current_stage: null });
    const startSpy = vi
      .spyOn(investigationService, "startInvestigation")
      .mockImplementation(
        () =>
          new Promise<Investigation>((resolve) => {
            resolveStart = resolve;
          }),
      );
    vi.spyOn(investigationService, "listInvestigations").mockResolvedValue({
      items: [],
      total: 0,
      limit: 10,
      offset: 0,
    });
    vi.spyOn(investigationService, "getInvestigation").mockResolvedValue(queuedInv);
    vi.spyOn(investigationService, "getInvestigationSteps").mockResolvedValue({
      investigation_id: queuedInv.id,
      status: "queued",
      job_id: queuedInv.job_id,
      job_status: "queued",
      attempt_count: 1,
      max_attempts: 2,
      execution_metadata: {},
      steps: [],
      events: [],
    });

    render(<TestInvestigationsApp initialEntries={["/investigations"]} />);

    const textarea = await screen.findByLabelText("Investigation Question");
    // Too short question shows validation error and avoids API call
    fireEvent.change(textarea, { target: { value: "hi" } });
    fireEvent.click(screen.getByRole("button", { name: "Start Investigation" }));
    expect(
      await screen.findByText(/at least 3 characters/i),
    ).toBeInTheDocument();
    expect(startSpy).not.toHaveBeenCalled();

    // Select repository -> snapshot selector lists ONLY complete snapshots
    fireEvent.change(screen.getByLabelText("Repository scope"), {
      target: { value: REPO_A_ID },
    });
    await waitFor(() => {
      expect(investigationService.listRepositorySnapshots).toHaveBeenCalledWith(
        ORG_A_ID,
        PROJ_A_ID,
        REPO_A_ID,
        { limit: 30 },
        expect.anything(),
      );
    });
    expect(
      await screen.findByText(/1 incomplete snapshot\(s\) hidden/i),
    ).toBeInTheDocument();

    const snapSelect = screen.getByLabelText("Repository snapshot") as HTMLSelectElement;
    expect(Array.from(snapSelect.options).some((o) => o.value === SNAP_COMPLETE_ID)).toBe(true);
    expect(Array.from(snapSelect.options).some((o) => o.value === SNAP_INCOMPLETE_ID)).toBe(false);
    fireEvent.change(snapSelect, { target: { value: SNAP_COMPLETE_ID } });

    // Click example prompt button
    fireEvent.click(
      screen.getByRole("button", {
        name: "Identify the callers and dependencies of verify_request.",
      }),
    );

    // Submit once -> pending guard disables button while in-flight
    const submitBtn = screen.getByRole("button", { name: "Start Investigation" });
    fireEvent.click(submitBtn);
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Starting\.\.\./i })).toBeDisabled();
    });
    expect(startSpy).toHaveBeenCalledTimes(1);
    expect(startSpy).toHaveBeenCalledWith(ORG_A_ID, PROJ_A_ID, {
      question: "Identify the callers and dependencies of verify_request.",
      repository_id: REPO_A_ID,
      snapshot_id: SNAP_COMPLETE_ID,
      source_scope: "all",
    });

    await act(async () => {
      resolveStart(queuedInv);
    });

    // Navigates cleanly to InvestigationDetailPage
    expect(
      await screen.findByRole("heading", {
        name: "Why is verify_request returning 401 on refreshed tokens?",
      }),
    ).toBeInTheDocument();
  });

  it("supports list status badges, status filters, pagination, empty state, and error handling", async () => {
    const itemsPage1 = [
      makeInvestigation({ id: INV_1_ID, status: "completed", question: "Completed Q1" }),
      makeInvestigation({ id: INV_2_ID, status: "failed", question: "Failed Q2", retryable: true }),
    ];
    let forceError = false;
    const listSpy = vi
      .spyOn(investigationService, "listInvestigations")
      .mockImplementation(async (_orgId, _projectId, params = {}) => {
        if (forceError) {
          throw new Error("Upstream timeout");
        }
        if (params.status === "failed") {
          return { items: [itemsPage1[1]], total: 1, limit: 10, offset: 0 };
        }
        if (params.status === "running") {
          return { items: [], total: 0, limit: 10, offset: 0 };
        }
        return { items: itemsPage1, total: 12, limit: 10, offset: params.offset ?? 0 };
      });

    render(<TestInvestigationsApp initialEntries={[`/projects/${PROJ_A_ID}/investigations`]} />);

    expect(await screen.findByText("Completed Q1")).toBeInTheDocument();
    expect(screen.getByText("Failed Q2")).toBeInTheDocument();
    expect(screen.getAllByText("Completed").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("Failed").length).toBeGreaterThanOrEqual(1);

    // Pagination Next button enabled since total = 12 > 10
    const nextBtn = screen.getByRole("button", { name: "Next" });
    expect(nextBtn).toBeEnabled();

    // Filter by Failed
    fireEvent.click(screen.getByRole("button", { name: "Failed" }));
    await waitFor(() => {
      expect(listSpy).toHaveBeenCalledWith(
        ORG_A_ID,
        PROJ_A_ID,
        { status: "failed", limit: 10, offset: 0 },
        expect.anything(),
      );
    });

    // Empty state on Running filter
    fireEvent.click(screen.getByRole("button", { name: "Running" }));
    expect(await screen.findByText("No running investigations")).toBeInTheDocument();

    // Click All & paginate to offset 10
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();
    });
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => {
      expect(listSpy).toHaveBeenCalledWith(
        ORG_A_ID,
        PROJ_A_ID,
        { status: undefined, limit: 10, offset: 10 },
        expect.anything(),
      );
    });

    // Error state on switching to an uncached filter
    forceError = true;
    fireEvent.click(screen.getByRole("button", { name: "Completed" }));
    expect(await screen.findByText("Upstream timeout")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry load" })).toBeInTheDocument();
  });

  it("streams live SSE progress with deduplication, terminal close, and polling fallback on SSE errors", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    globalThis.EventSource = MockEventSource as unknown as typeof EventSource;

    let currentInv = makeInvestigation({ status: "running", current_stage: "planner" });
    const initialEvents: InvestigationProgressEvent[] = [
      {
        id: "e1",
        sequence_no: 1,
        event_type: "investigation.started",
        agent_name: null,
        iteration_number: 1,
        status: "running",
        message: "Investigation worker picked up job.",
        metadata: {},
        created_at: "2026-12-23T10:00:00Z",
      },
      {
        id: "e2",
        sequence_no: 2,
        event_type: "agent.completed",
        agent_name: "request_validator",
        iteration_number: 1,
        status: "completed",
        message: "Scope locked cleanly.",
        metadata: {},
        created_at: "2026-12-23T10:00:01Z",
      },
    ];
    const emptySteps: InvestigationStepsResponse = {
      investigation_id: INV_1_ID,
      status: "running",
      job_id: currentInv.job_id,
      job_status: "running",
      attempt_count: 1,
      max_attempts: 2,
      execution_metadata: {},
      steps: [],
      events: initialEvents,
    };

    const detailSpy = vi
      .spyOn(investigationService, "getInvestigation")
      .mockImplementation(async () => currentInv);
    vi.spyOn(investigationService, "getInvestigationSteps").mockResolvedValue(emptySteps);
    vi.spyOn(investigationService, "getInvestigationReport").mockImplementation(async () =>
      makeReport(currentInv),
    );

    render(
      <TestInvestigationsApp
        initialEntries={[`/projects/${PROJ_A_ID}/investigations/${INV_1_ID}`]}
      />,
    );

    expect(await screen.findByText("Live SSE stream")).toBeInTheDocument();
    expect(MockEventSource.instances).toHaveLength(1);
    const stream = MockEventSource.instances[0];
    expect(stream.withCredentials).toBe(true);
    expect(stream.url).toContain("after_sequence=2");

    // Emit duplicate sequence 2 AND new sequence 3 + heartbeat
    act(() => {
      stream.emit("agent.completed", initialEvents[1]);
      stream.emit("agent.started", {
        id: "e3",
        sequence_no: 3,
        event_type: "agent.started",
        agent_name: "researcher",
        iteration_number: 1,
        status: "running",
        message: "Searching dense and lexical lanes.",
        metadata: {},
        created_at: "2026-12-23T10:00:02Z",
      });
      stream.emit("heartbeat", { timestamp: "2026-12-23T10:00:03Z" });
    });

    expect(await screen.findByText("Searching dense and lexical lanes.")).toBeInTheDocument();

    // Expand Lifecycle Events to confirm sequence deduplication (only one #2 entry)
    fireEvent.click(screen.getByRole("button", { name: /Lifecycle Events/i }));
    expect(screen.getAllByText(/#2/)).toHaveLength(1);
    expect(screen.getByText(/#3/)).toBeInTheDocument();

    // Trigger 4 SSE errors -> degrades gracefully to polling fallback
    for (let i = 0; i < 4; i += 1) {
      act(() => {
        MockEventSource.instances[MockEventSource.instances.length - 1].triggerError();
      });
      if (i < 3) {
        await act(async () => {
          vi.advanceTimersByTime(5000);
        });
      }
    }

    expect(await screen.findByText("Live polling fallback")).toBeInTheDocument();
    const callsBeforePoll = detailSpy.mock.calls.length;
    await act(async () => {
      vi.advanceTimersByTime(3000);
    });
    expect(detailSpy.mock.calls.length).toBeGreaterThan(callsBeforePoll);

    // Next investigation completes -> report loads cleanly
    currentInv = makeInvestigation({ status: "completed" });
    await act(async () => {
      vi.advanceTimersByTime(3000);
    });
    expect(await screen.findByText("Investigation Summary")).toBeInTheDocument();
  });

  it("renders report findings prioritized by verification, markdown toggle, citation jump, and EvidenceExplorer actions", async () => {
    const completedInv = makeInvestigation({ status: "completed" });
    vi.spyOn(investigationService, "getInvestigation").mockResolvedValue(completedInv);
    vi.spyOn(investigationService, "getInvestigationSteps").mockResolvedValue({
      investigation_id: INV_1_ID,
      status: "completed",
      job_id: completedInv.job_id,
      job_status: "completed",
      attempt_count: 1,
      max_attempts: 2,
      execution_metadata: {},
      steps: makeReport(completedInv).agent_steps,
      events: [],
    });
    vi.spyOn(investigationService, "getInvestigationReport").mockResolvedValue(
      makeReport(completedInv),
    );

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });

    render(
      <TestInvestigationsApp
        initialEntries={[`/projects/${PROJ_A_ID}/investigations/${INV_1_ID}`]}
      />,
    );

    expect(await screen.findByText("Verified Findings (1)")).toBeInTheDocument();
    expect(
      screen.getByText("Inferred Explanations & Partially Supported Hypotheses (1)"),
    ).toBeInTheDocument();
    expect(screen.getByText("Rejected & Contradicted Claims (1)")).toBeInTheDocument();
    expect(
      screen.getByText("Token type mismatch check rejects refresh token misuse"),
    ).toBeInTheDocument();

    // Clicking [E1] citation focuses and auto-expands E1 snippet in Evidence Catalogue
    const citeButton = screen.getByRole("button", {
      name: /E1.*backend\/app\/auth\/jwt\.py:42-58/i,
    });
    fireEvent.click(citeButton);
    expect(
      await screen.findByText(/def verify_request\(token: str\):/i),
    ).toBeInTheDocument();

    // Copy Ref & Copy Path buttons
    fireEvent.click(screen.getByRole("button", { name: "Copy reference E1" }));
    fireEvent.click(screen.getByRole("button", { name: "Copy path backend/app/auth/jwt.py" }));
    expect(writeText).toHaveBeenCalledWith("E1");
    expect(writeText).toHaveBeenCalledWith("backend/app/auth/jwt.py");

    // Provenance GitHub deep link present on repo_file with commit SHA
    const githubLink = screen.getByRole("link", { name: /GitHub/i });
    expect(githubLink).toHaveAttribute(
      "href",
      "https://github.com/acme-gh/api-gateway/blob/abc1234567890def/backend/app/auth/jwt.py#L42-L58",
    );

    // Raw Canonical Markdown toggle
    fireEvent.click(screen.getByRole("button", { name: "Raw Canonical Markdown" }));
    expect(await screen.findByText(/# OpsPilot Investigation Report/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Structured View" }));
    expect(await screen.findByText("Verified Findings (1)")).toBeInTheDocument();
  });

  it("handles failed Ollama unavailable cleanly, supports retry when retryable, and enforces viewer RBAC", async () => {
    const failedRetryable = makeInvestigation({
      status: "failed",
      retryable: true,
      error_code: "llm_provider_unavailable",
      error_message: "Ollama service unreachable on localhost:11434",
      finding_count: 0,
      evidence_count: 0,
      supported_finding_count: 0,
    });
    const queuedAfterRetry = makeInvestigation({
      status: "queued",
      retryable: false,
      error_code: null,
      error_message: null,
      attempt_count: 2,
    });

    vi.spyOn(investigationService, "getInvestigation").mockResolvedValue(failedRetryable);
    vi.spyOn(investigationService, "getInvestigationSteps").mockResolvedValue({
      investigation_id: INV_1_ID,
      status: "failed",
      job_id: failedRetryable.job_id,
      job_status: "failed",
      attempt_count: 1,
      max_attempts: 2,
      execution_metadata: {},
      steps: [],
      events: [],
    });
    const reportSpy = vi.spyOn(investigationService, "getInvestigationReport");
    const retrySpy = vi
      .spyOn(investigationService, "retryInvestigation")
      .mockResolvedValue(queuedAfterRetry);

    const { unmount } = render(
      <TestInvestigationsApp
        initialEntries={[`/projects/${PROJ_A_ID}/investigations/${INV_1_ID}`]}
      />,
    );

    expect(await screen.findByText("Local LLM provider unavailable")).toBeInTheDocument();
    expect(screen.getByText("Ollama service unreachable on localhost:11434")).toBeInTheDocument();
    // Never fetch or render a fake report on failed state
    expect(reportSpy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Retry Investigation" }));
    await waitFor(() => {
      expect(retrySpy).toHaveBeenCalledWith(ORG_A_ID, PROJ_A_ID, INV_1_ID);
    });
    unmount();

    // Viewer cannot retry or start new investigations
    useWorkspaceStore.getState().setActiveOrganizationId(ORG_B_ID);
    const betaViewer: AuthenticatedUser = {
      ...USER,
      organizations: [USER.organizations[1]],
    };
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(betaViewer);
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue([ORGS[1]]);
    vi.spyOn(projectService, "getProject").mockResolvedValue(PROJECT_B);
    vi.spyOn(investigationService, "listInvestigations").mockResolvedValue({
      items: [],
      total: 0,
      limit: 10,
      offset: 0,
    });

    const { unmount: unmountViewerDetail } = render(
      <TestInvestigationsApp
        initialEntries={[`/projects/${PROJ_B_ID}/investigations/${INV_1_ID}`]}
      />,
    );
    expect(await screen.findByText("Local LLM provider unavailable")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Retry Investigation" }),
    ).not.toBeInTheDocument();
    unmountViewerDetail();

    render(<TestInvestigationsApp initialEntries={["/investigations"]} />);
    expect(await screen.findByText("Read-only Viewer")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start Investigation" })).toBeDisabled();
  });

  it("isolates organization switches and renders live investigations on ProjectDetailPage", async () => {
    const invA = makeInvestigation({ question: "Acme Auth Root Cause" });
    const listSpy = vi
      .spyOn(investigationService, "listInvestigations")
      .mockImplementation(async (orgId) => {
        if (orgId === ORG_A_ID) {
          return { items: [invA], total: 1, limit: 10, offset: 0 };
        }
        return { items: [], total: 0, limit: 10, offset: 0 };
      });

    render(<TestInvestigationsApp initialEntries={[`/projects/${PROJ_A_ID}`]} />);

    // ProjectDetailPage shows real investigation and workspace CTA link
    expect(await screen.findByText("Acme Auth Root Cause")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /Open Investigation Workspace/i }),
    ).toHaveAttribute("href", `/projects/${PROJ_A_ID}/investigations`);

    // Switch to Beta Observer -> Acme investigation disappears cleanly
    fireEvent.click(screen.getByRole("button", { name: "Switch organization" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Beta Observer/i }));

    await waitFor(() => {
      expect(listSpy).toHaveBeenCalledWith(
        ORG_B_ID,
        expect.any(String),
        expect.any(Object),
        expect.anything(),
      );
    });
    expect(screen.queryByText("Acme Auth Root Cause")).not.toBeInTheDocument();
  });
});
