import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MotionConfig } from "framer-motion";
import { MemoryRouter, useRoutes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { routes } from "@/router";
import * as approvalService from "@/services/approvalService";
import * as authService from "@/services/authService";
import * as healthService from "@/services/healthService";
import * as ingestionService from "@/services/ingestionService";
import * as investigationService from "@/services/investigationService";
import * as organizationService from "@/services/organizationService";
import * as projectService from "@/services/projectService";
import * as repositoryService from "@/services/repositoryService";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import { ApiClientError } from "@/types/api";
import type {
  ActionExecution,
  ActionProposalDetail,
  ActionProposalSummary,
} from "@/types/approval";
import type { AuthenticatedUser } from "@/types/auth";
import type {
  Investigation,
  InvestigationEvidenceItem,
  InvestigationReportResponse,
  RepositorySnapshotSummary,
} from "@/types/investigation";
import type { MembershipRole, OrganizationSummary } from "@/types/organization";
import type { Project } from "@/types/project";
import type { Repository } from "@/types/repository";

const ORG_A_ID = "11111111-1111-1111-1111-111111111111";
const ORG_B_ID = "22222222-2222-2222-2222-222222222222";
const PROJ_A_ID = "33333333-3333-3333-3333-333333333333";
const PROJ_B_ID = "44444444-4444-4444-4444-444444444444";
const REPO_A_ID = "55555555-5555-5555-5555-555555555555";
const REPO_B_ID = "55555555-5555-5555-5555-555555555566";
const SNAP_OLD_ID = "66666666-6666-6666-6666-666666666661";
const SNAP_NEW_ID = "66666666-6666-6666-6666-666666666662";
const INV_DONE_ID = "77777777-7777-7777-7777-777777777771";
const INV_PARTIAL_ID = "77777777-7777-7777-7777-777777777772";
const INV_QUEUED_ID = "77777777-7777-7777-7777-777777777773";
const INV_PROJ_WIDE_ID = "77777777-7777-7777-7777-777777777774";
const FINDING_SUP_ID = "88888888-8888-8888-8888-888888888881";
const FINDING_PART_ID = "88888888-8888-8888-8888-888888888882";
const FINDING_UNSUP_ID = "88888888-8888-8888-8888-888888888883";
const EV_1_ID = "99999999-9999-9999-9999-999999999991";
const EV_2_ID = "99999999-9999-9999-9999-999999999992";
const EV_3_ID = "99999999-9999-9999-9999-999999999993";
const PROP_LINKED_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1";
const PROP_STANDALONE_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2";
const USER_ID = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb";
const OTHER_USER_ID = "cccccccc-cccc-cccc-cccc-cccccccccccc";
const HASH_A = "a".repeat(64);
const COMMIT_OLD = "1".repeat(40);
const COMMIT_NEW = "2".repeat(40);

function makeUser(roleA: MembershipRole = "member"): AuthenticatedUser {
  return {
    id: USER_ID,
    email: `${roleA}@opspilot.local`,
    full_name: `${roleA.toUpperCase()} User`,
    is_active: true,
    created_at: "2026-12-26T00:00:00Z",
    organizations: [
      {
        organization_id: ORG_A_ID,
        organization_name: "Acme Engineering",
        organization_slug: "acme-engineering",
        role: roleA,
      },
      {
        organization_id: ORG_B_ID,
        organization_name: "Beta Workspace",
        organization_slug: "beta-workspace",
        role: "owner",
      },
    ],
  };
}

function makeOrgs(roleA: MembershipRole = "member"): OrganizationSummary[] {
  return [
    {
      id: ORG_A_ID,
      name: "Acme Engineering",
      slug: "acme-engineering",
      role: roleA,
      project_count: 1,
      created_at: "2026-12-26T00:00:00Z",
      updated_at: "2026-12-26T00:00:00Z",
    },
    {
      id: ORG_B_ID,
      name: "Beta Workspace",
      slug: "beta-workspace",
      role: "owner",
      project_count: 1,
      created_at: "2026-12-26T00:00:00Z",
      updated_at: "2026-12-26T00:00:00Z",
    },
  ];
}

const PROJECT_A: Project = {
  id: PROJ_A_ID,
  organization_id: ORG_A_ID,
  name: "Retry Gateway",
  slug: "retry-gateway",
  description: "Retry policy service",
  status: "active",
  created_at: "2026-12-26T00:00:00Z",
  updated_at: "2026-12-26T00:00:00Z",
};

const PROJECT_B: Project = {
  id: PROJ_B_ID,
  organization_id: ORG_B_ID,
  name: "Beta Telemetry",
  slug: "beta-telemetry",
  description: "Beta org telemetry",
  status: "active",
  created_at: "2026-12-26T00:00:00Z",
  updated_at: "2026-12-26T00:00:00Z",
};

const REPO_A: Repository = {
  id: REPO_A_ID,
  organization_id: ORG_A_ID,
  project_id: PROJ_A_ID,
  integration_id: null,
  connected_by_user_id: USER_ID,
  github_repo_id: 101,
  owner_name: "acme",
  repo_name: "retry-service",
  full_name: "acme/retry-service",
  default_branch: "main",
  is_private: true,
  html_url: "https://github.com/acme/retry-service",
  description: "Retry worker",
  index_status: "ready",
  last_indexed_commit_sha: COMMIT_NEW,
  last_error_message: null,
  last_synced_at: "2026-12-26T10:00:00Z",
  created_at: "2026-12-26T00:00:00Z",
  updated_at: "2026-12-26T10:00:00Z",
};

const REPO_B: Repository = {
  ...REPO_A,
  id: REPO_B_ID,
  github_repo_id: 102,
  repo_name: "billing-service",
  full_name: "acme/billing-service",
};

const SNAP_NEW: RepositorySnapshotSummary = {
  id: SNAP_NEW_ID,
  organization_id: ORG_A_ID,
  project_id: PROJ_A_ID,
  repository_id: REPO_A_ID,
  branch_name: "main",
  commit_sha: COMMIT_NEW,
  tree_sha: "3".repeat(40),
  status: "complete",
  file_count: 14,
  expected_file_count: 14,
  created_at: "2026-12-26T10:00:00Z",
};

const SNAP_OLD: RepositorySnapshotSummary = {
  id: SNAP_OLD_ID,
  organization_id: ORG_A_ID,
  project_id: PROJ_A_ID,
  repository_id: REPO_A_ID,
  branch_name: "main",
  commit_sha: COMMIT_OLD,
  tree_sha: "4".repeat(40),
  status: "complete",
  file_count: 12,
  expected_file_count: 12,
  created_at: "2026-12-25T10:00:00Z",
};

function makeInvestigation(overrides: Partial<Investigation> = {}): Investigation {
  return {
    id: INV_DONE_ID,
    organization_id: ORG_A_ID,
    project_id: PROJ_A_ID,
    repository_id: REPO_A_ID,
    snapshot_id: SNAP_NEW_ID,
    resolved_snapshot_id: SNAP_NEW_ID,
    resolved_commit_sha: COMMIT_NEW,
    created_by_user_id: USER_ID,
    question: "Why does calculate_retry_delay exceed 30 seconds?",
    source_scope: "all",
    status: "completed",
    current_stage: "report_composer",
    evidence_count: 3,
    finding_count: 3,
    supported_finding_count: 1,
    duration_ms: 1500,
    retryable: false,
    job_id: null,
    job_status: "completed",
    attempt_count: 1,
    max_attempts: 2,
    error_code: null,
    error_message: null,
    execution_metadata: {},
    warnings: [],
    started_at: "2026-12-26T09:00:00Z",
    completed_at: "2026-12-26T09:01:00Z",
    created_at: "2026-12-26T09:00:00Z",
    updated_at: "2026-12-26T09:01:00Z",
    ...overrides,
  };
}

function makeEvidence(snapshotId = SNAP_NEW_ID): InvestigationEvidenceItem[] {
  return [
    {
      id: EV_1_ID,
      evidence_ref: "E1",
      document_id: "doc-1",
      document_version_id: "ver-1",
      document_chunk_id: "chk-1",
      repository_id: REPO_A_ID,
      repository_snapshot_id: snapshotId,
      file_path: "main.py",
      source_type: "repo_file",
      language: "Python",
      start_line: 5,
      end_line: 11,
      commit_sha: snapshotId === SNAP_OLD_ID ? COMMIT_OLD : COMMIT_NEW,
      git_blob_sha: "5".repeat(40),
      excerpt: "return BASE_DELAY_SECONDS * (2 ** attempt)",
      rrf_score: 0.92,
      retrieval_lanes: ["dense", "lexical"],
    },
    {
      id: EV_2_ID,
      evidence_ref: "E2",
      document_id: "doc-2",
      document_version_id: "ver-2",
      document_chunk_id: "chk-2",
      repository_id: null,
      repository_snapshot_id: null,
      file_path: "docs/retry-policy.md",
      source_type: "uploaded_doc",
      language: "Markdown",
      start_line: 1,
      end_line: 10,
      commit_sha: null,
      git_blob_sha: null,
      excerpt: "Retry delay must be capped at 30 seconds.",
      rrf_score: 0.86,
      retrieval_lanes: ["dense"],
    },
    {
      id: EV_3_ID,
      evidence_ref: "E3",
      document_id: "doc-3",
      document_version_id: "ver-3",
      document_chunk_id: "chk-3",
      repository_id: REPO_B_ID,
      repository_snapshot_id: "66666666-6666-6666-6666-666666666699",
      file_path: "billing/worker.py",
      source_type: "repo_file",
      language: "Python",
      start_line: 14,
      end_line: 22,
      commit_sha: "7".repeat(40),
      git_blob_sha: "8".repeat(40),
      excerpt: "charge_retry_delay = 60",
      rrf_score: 0.72,
      retrieval_lanes: ["lexical"],
    },
  ];
}

function makeReport(inv: Investigation, snapshotId = SNAP_NEW_ID): InvestigationReportResponse {
  const evidence = makeEvidence(snapshotId);
  return {
    investigation: inv,
    executive_summary: "calculate_retry_delay lacks an upper cap of 30 seconds.",
    reasoning_summary: "Verified across main.py [E1] and docs/retry-policy.md [E2].",
    final_report_md: "# Report\n\nUncapped retry delay in main.py [E1].",
    plan: null,
    findings: [
      {
        id: FINDING_SUP_ID,
        finding_order: 1,
        title: "calculate_retry_delay omits 30s upper bound",
        finding_type: "verified_finding",
        support_status: "supported",
        severity: "high",
        confidence_score: 0.96,
        statement: "Executable return statement multiplies base delay without min(..., 30) [E1].",
        observed_facts: ["main.py line 9 omits MAX_RETRY_DELAY_SECONDS cap."],
        inferred_explanations: [],
        verification_notes: "Verified against executable code.",
        citations: [
          {
            evidence_ref: "E1",
            evidence_item_id: EV_1_ID,
            chunk_id: "chk-1",
            document_id: "doc-1",
            document_version_id: "ver-1",
            repository_id: REPO_A_ID,
            repository_snapshot_id: snapshotId,
            file_path: "main.py",
            source_type: "repo_file",
            language: "Python",
            start_line: 5,
            end_line: 11,
            commit_sha: snapshotId === SNAP_OLD_ID ? COMMIT_OLD : COMMIT_NEW,
            git_blob_sha: "5".repeat(40),
            relevance_note: "Uncapped exponential backoff",
          },
        ],
      },
      {
        id: FINDING_PART_ID,
        finding_order: 2,
        title: "Retry runbook expects 30s cap",
        finding_type: "inference",
        support_status: "partially_supported",
        severity: "medium",
        confidence_score: 0.65,
        statement: "Runbook specifies min(base * 2^attempt, 30) [E2].",
        observed_facts: ["Documented in docs/retry-policy.md."],
        inferred_explanations: ["Mismatch with runtime config."],
        verification_notes: "Documentation expectation.",
        citations: [
          {
            evidence_ref: "E2",
            evidence_item_id: EV_2_ID,
            chunk_id: "chk-2",
            document_id: "doc-2",
            document_version_id: "ver-2",
            repository_id: null,
            repository_snapshot_id: null,
            file_path: "docs/retry-policy.md",
            source_type: "uploaded_doc",
            language: "Markdown",
            start_line: 1,
            end_line: 10,
            commit_sha: null,
            git_blob_sha: null,
            relevance_note: "Policy spec",
          },
        ],
      },
      {
        id: FINDING_UNSUP_ID,
        finding_order: 3,
        title: "Speculative DNS timeout hypothesis",
        finding_type: "hypothesis",
        support_status: "unsupported",
        severity: "low",
        confidence_score: 0.2,
        statement: "No DNS evidence found.",
        observed_facts: [],
        inferred_explanations: [],
        verification_notes: "Insufficient evidence.",
        citations: [],
      },
    ],
    evidence,
    agent_steps: [],
    uncertainties: [],
    warnings: [],
  };
}

function makeLinkedProposalDetail(
  overrides: Partial<ActionProposalDetail> = {},
): ActionProposalDetail {
  return {
    id: PROP_LINKED_ID,
    organization_id: ORG_A_ID,
    project_id: PROJ_A_ID,
    repository_id: REPO_A_ID,
    repository_full_name: "acme/retry-service",
    requested_by_user_id: USER_ID,
    requester_email: "member@opspilot.local",
    requester_full_name: "Member User",
    source_investigation_id: INV_DONE_ID,
    source_investigation_question: "Why does calculate_retry_delay exceed 30 seconds?",
    source_investigation_status: "completed",
    linked_findings_count: 1,
    source_snapshot_id: SNAP_NEW_ID,
    source_snapshot_branch: "main",
    source_snapshot_status: "complete",
    latest_branch_snapshot_id: SNAP_NEW_ID,
    latest_branch_snapshot_commit_sha: COMMIT_NEW,
    snapshot_freshness: "CURRENT",
    baseline_eligible: true,
    baseline_eligibility_reason: null,
    action_type: "MODIFY_FILE",
    title: "Cap retry delay at 30 seconds in main.py",
    description: "Enforce MAX_RETRY_DELAY_SECONDS = 30.",
    target_branch: "main",
    base_commit_sha: COMMIT_NEW,
    payload_schema_version: "1.0",
    payload_sha256: HASH_A,
    status: "APPROVED",
    submitted_at: "2026-12-26T10:05:00Z",
    expires_at: "2026-12-27T10:05:00Z",
    reviewed_by_user_id: OTHER_USER_ID,
    reviewer_email: "owner@opspilot.local",
    reviewed_at: "2026-12-26T10:10:00Z",
    decision_comment: "Verified against E1",
    approved_payload_sha256: HASH_A,
    cancelled_by_user_id: null,
    cancelled_at: null,
    cancellation_reason: null,
    stale_at: null,
    stale_reason: null,
    execution_status: "SUCCEEDED",
    integrity_verified: true,
    file_counts: { added: 0, modified: 1, deleted: 0, total_operations: 1 },
    created_at: "2026-12-26T10:00:00Z",
    updated_at: "2026-12-26T10:15:00Z",
    file_operations: [
      {
        path: "main.py",
        operation_type: "MODIFY_FILE",
        expected_blob_sha: "5".repeat(40),
        proposed_content: "return min(BASE_DELAY_SECONDS * (2 ** attempt), 30)\n",
        unified_diff: null,
        source_metadata: {
          summary: "Cap delay",
          language: "python",
          finding_ref: FINDING_SUP_ID,
          evidence_refs: ["E1"],
        },
      },
    ],
    pull_request: null,
    finding_ids: [FINDING_SUP_ID],
    linked_findings: [
      {
        id: FINDING_SUP_ID,
        title: "calculate_retry_delay omits 30s upper bound",
        support_status: "supported",
        finding_type: "verified_finding",
      },
    ],
    evidence_references: [
      {
        evidence_id: EV_1_ID,
        evidence_ref: "E1",
        document_id: "doc-1",
        document_version_id: "ver-1",
        repository_id: REPO_A_ID,
        repository_snapshot_id: SNAP_NEW_ID,
        file_path: "main.py",
        start_line: 5,
        end_line: 11,
        commit_sha: COMMIT_NEW,
        git_blob_sha: "5".repeat(40),
      },
    ],
    canonical_payload_snapshot: '{"action_type":"MODIFY_FILE"}',
    integrity_error: null,
    execution_notice: "Controlled execution.",
    ...overrides,
  };
}

function makeExecution(overrides: Partial<ActionExecution> = {}): ActionExecution {
  return {
    id: "exec-1",
    organization_id: ORG_A_ID,
    project_id: PROJ_A_ID,
    proposal_id: PROP_LINKED_ID,
    repository_id: REPO_A_ID,
    requested_by_user_id: OTHER_USER_ID,
    requester_email: "owner@opspilot.local",
    approved_payload_sha256: HASH_A,
    idempotency_key: "exec-idem-1",
    status: "SUCCEEDED",
    current_stage: "COMPLETED",
    attempt_count: 1,
    started_at: "2026-12-26T10:12:00Z",
    completed_at: "2026-12-26T10:15:00Z",
    failure_code: null,
    failure_message: null,
    github_repository_id: 101,
    github_branch_name: "opspilot/cap-retry-delay",
    target_branch: "main",
    base_commit_sha: COMMIT_NEW,
    resulting_tree_sha: "9".repeat(40),
    resulting_commit_sha: "f".repeat(40),
    created_pull_request_number: 77,
    pull_request_url: "https://github.com/acme/retry-service/pull/77",
    remote_verification_json: {},
    last_reconciled_at: null,
    cancelled_by_user_id: null,
    cancelled_at: null,
    cancellation_reason: null,
    created_at: "2026-12-26T10:12:00Z",
    updated_at: "2026-12-26T10:15:00Z",
    ...overrides,
  };
}

function renderApp(initialEntries: string[]) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  function Outlet() {
    return useRoutes(routes);
  }
  return render(
    <QueryClientProvider client={queryClient}>
      <MotionConfig reducedMotion="user">
        <MemoryRouter initialEntries={initialEntries}>
          <Outlet />
        </MemoryRouter>
      </MotionConfig>
    </QueryClientProvider>,
  );
}

describe("Task 13 Milestone 2 Frontend Investigation-to-Proposal & Bidirectional Provenance", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useWorkspaceStore.getState().clearActiveOrganization();
    useWorkspaceStore.getState().setActiveOrganizationId(ORG_A_ID);

    vi.spyOn(healthService, "fetchHealth").mockResolvedValue({
      status: "ok",
      service: "OpsPilot API",
      version: "0.1.0",
      environment: "test",
    });
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser("member"));
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs("member"));
    vi.spyOn(projectService, "listProjects").mockImplementation(async (orgId) => ({
      items: orgId === ORG_A_ID ? [PROJECT_A] : [PROJECT_B],
      total: 1,
      limit: 100,
      offset: 0,
    }));
    vi.spyOn(projectService, "getProject").mockResolvedValue(PROJECT_A);
    vi.spyOn(repositoryService, "listProjectRepositories").mockImplementation(async (orgId) => ({
      items: orgId === ORG_A_ID ? [REPO_A, REPO_B] : [],
      total: orgId === ORG_A_ID ? 2 : 0,
      limit: 100,
      offset: 0,
    }));
    vi.spyOn(investigationService, "listRepositorySnapshots").mockResolvedValue({
      items: [SNAP_NEW, SNAP_OLD],
      total: 2,
      limit: 30,
      offset: 0,
    });
    vi.spyOn(ingestionService, "listRepositorySyncJobs").mockResolvedValue({
      items: [],
      total: 0,
      limit: 5,
      offset: 0,
    });
    vi.spyOn(approvalService, "listProposalAuditEvents").mockResolvedValue({
      items: [],
      total: 0,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(approvalService, "listExecutionAuditEvents").mockResolvedValue({
      items: [],
      total: 0,
      limit: 100,
      offset: 0,
    });
  });

  it("supports standalone vs completed/partial investigation selection, finding/evidence picking, and exact provenance payload submission", async () => {
    const invDone = makeInvestigation({ id: INV_DONE_ID, status: "completed" });
    const invProjWide = makeInvestigation({
      id: INV_PROJ_WIDE_ID,
      status: "partial",
      repository_id: null,
      snapshot_id: null,
      resolved_snapshot_id: null,
      resolved_commit_sha: null,
      question: "Project-wide partial retry & billing review",
    });
    const invQueued = makeInvestigation({
      id: INV_QUEUED_ID,
      status: "queued",
      question: "Queued incomplete run",
    });

    vi.spyOn(investigationService, "listInvestigations").mockResolvedValue({
      items: [invProjWide, invDone, invQueued],
      total: 3,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(investigationService, "getInvestigation").mockImplementation(async (_o, _p, invId) =>
      invId === INV_PROJ_WIDE_ID ? invProjWide : invDone,
    );
    vi.spyOn(investigationService, "getInvestigationReport").mockImplementation(
      async (_o, _p, invId) => makeReport(invId === INV_PROJ_WIDE_ID ? invProjWide : invDone),
    );
    vi.spyOn(approvalService, "listOrganizationProposals").mockResolvedValue({
      items: [],
      total: 0,
      limit: 12,
      offset: 0,
    });

    const createdResult = makeLinkedProposalDetail({ id: "new-prop-1", status: "DRAFT" });
    const createSpy = vi
      .spyOn(approvalService, "createDraftProposal")
      .mockResolvedValue(createdResult);
    vi.spyOn(approvalService, "submitProposal").mockResolvedValue({
      ...createdResult,
      status: "PENDING_APPROVAL",
    });
    vi.spyOn(approvalService, "getProposalDetail").mockResolvedValue(createdResult);

    renderApp(["/approvals"]);

    fireEvent.click(await screen.findByRole("button", { name: "New Proposal" }));
    expect(await screen.findByText("Standalone Proposal")).toBeInTheDocument();

    const invSelect = screen.getByLabelText("Source investigation");
    // Only completed & partial investigations appear; queued is excluded
    expect(within(invSelect).getByText(/Project-wide partial retry/i)).toBeInTheDocument();
    expect(within(invSelect).getByText(/Why does calculate_retry_delay/i)).toBeInTheDocument();
    expect(within(invSelect).queryByText(/Queued incomplete run/i)).not.toBeInTheDocument();

    // Standalone proposal creation still submits cleanly with source_investigation_id = null
    fireEvent.change(screen.getByPlaceholderText(/Enforce strict audience validation/i), {
      target: { value: "Standalone readme update" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Describe the proposed change/i), {
      target: { value: "Standalone rationale" },
    });
    fireEvent.change(screen.getByPlaceholderText("40-char commit SHA"), {
      target: { value: COMMIT_NEW },
    });
    fireEvent.change(screen.getByPlaceholderText("backend/app/core/security.py"), {
      target: { value: "README.md" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Full normalized UTF-8 file content/i), {
      target: { value: "# Docs\n" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create & Submit" }));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(
        ORG_A_ID,
        PROJ_A_ID,
        expect.objectContaining({
          source_investigation_id: null,
          finding_ids: [],
          evidence_ids: [],
        }),
      );
    });

    // Reopen dialog and link project-wide multi-repo investigation
    createSpy.mockClear();
    fireEvent.click(await screen.findByRole("button", { name: "New Proposal" }));
    fireEvent.change(screen.getByLabelText("Source investigation"), {
      target: { value: INV_PROJ_WIDE_ID },
    });

    expect(await screen.findByText("Investigation-Linked Proposal")).toBeInTheDocument();
    // Multi-repo notice prompts user to select target repository explicitly
    expect(
      await screen.findByText(/project-wide investigation references multiple repositories/i),
    ).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Proposal repository"), {
      target: { value: REPO_A_ID },
    });
    fireEvent.change(screen.getByLabelText("Proposal action type"), {
      target: { value: "MODIFY_FILE" },
    });

    // Cross-repo evidence (E3 in REPO_B) must be disabled with "Different repository"
    const e3Text = await screen.findByText(/billing\/worker\.py:14-22/i);
    const e3Label = e3Text.closest("label");
    expect(e3Label).not.toBeNull();
    expect(within(e3Label!).getByRole("checkbox")).toBeDisabled();
    expect(within(e3Label!).getByText(/Different repository/i)).toBeInTheDocument();

    // Select finding 1 and evidence E1 + E2, then explicitly attach finding 1 + ONLY E1 to Operation #1
    const findingLabel = screen
      .getByText("calculate_retry_delay omits 30s upper bound")
      .closest("label")!;
    fireEvent.click(within(findingLabel).getByRole("checkbox"));

    const e1Label = screen.getByText(/main\.py:5-11/i).closest("label")!;
    const e2Label = screen.getByText(/docs\/retry-policy\.md:1-10/i).closest("label")!;
    fireEvent.click(within(e1Label).getByRole("checkbox"));
    fireEvent.click(within(e2Label).getByRole("checkbox"));

    fireEvent.change(screen.getByLabelText("File operation finding reference"), {
      target: { value: FINDING_SUP_ID },
    });
    // Explicit per-operation checkbox attaches E1 (does NOT auto-attach E2 unless checked)
    fireEvent.click(screen.getByLabelText("Attach E1 to operation 1"));

    fireEvent.change(screen.getByPlaceholderText("40-char git blob SHA"), {
      target: { value: "5".repeat(40) },
    });
    fireEvent.change(screen.getByPlaceholderText("backend/app/core/security.py"), {
      target: { value: "main.py" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Full normalized UTF-8 file content/i), {
      target: { value: "return min(BASE * (2 ** attempt), 30)\n" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create & Submit" }));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(
        ORG_A_ID,
        PROJ_A_ID,
        expect.objectContaining({
          repository_id: REPO_A_ID,
          source_investigation_id: INV_PROJ_WIDE_ID,
          source_snapshot_id: SNAP_NEW_ID,
          finding_ids: [FINDING_SUP_ID],
          evidence_ids: [EV_1_ID, EV_2_ID],
          file_operations: [
            expect.objectContaining({
              path: "main.py",
              source_metadata: expect.objectContaining({
                finding_ref: FINDING_SUP_ID,
                evidence_refs: ["E1"],
              }),
            }),
          ],
        }),
      );
    });
  });

  it("warns on outdated investigation snapshot without silent substitution and resolves explicitly", async () => {
    const staleInv = makeInvestigation({
      id: INV_PARTIAL_ID,
      status: "partial",
      snapshot_id: SNAP_OLD_ID,
      resolved_snapshot_id: SNAP_OLD_ID,
      resolved_commit_sha: COMMIT_OLD,
    });
    vi.spyOn(investigationService, "listInvestigations").mockResolvedValue({
      items: [staleInv],
      total: 1,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(investigationService, "getInvestigation").mockResolvedValue(staleInv);
    vi.spyOn(investigationService, "getInvestigationReport").mockResolvedValue(
      makeReport(staleInv, SNAP_OLD_ID),
    );
    vi.spyOn(approvalService, "listOrganizationProposals").mockResolvedValue({
      items: [],
      total: 0,
      limit: 12,
      offset: 0,
    });

    renderApp([
      `/approvals?create=1&projectId=${PROJ_A_ID}&investigationId=${INV_PARTIAL_ID}&findingId=${FINDING_SUP_ID}`,
    ]);

    expect(
      await screen.findByText(/Investigation baseline mismatch: Newer complete snapshot/i),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Baseline snapshot")).toHaveValue(SNAP_OLD_ID);
    expect(screen.getByRole("button", { name: "Create & Submit" })).toBeDisabled();

    // User explicitly clicks Resolve -> switches to SNAP_NEW and clears mismatch
    fireEvent.click(
      screen.getByRole("button", {
        name: new RegExp(`Resolve: Switch to latest eligible snapshot \\(${COMMIT_NEW.slice(0, 8)}\\)`, "i"),
      }),
    );

    await waitFor(() => {
      expect(screen.getByLabelText("Baseline snapshot")).toHaveValue(SNAP_NEW_ID);
    });
    expect(screen.getByText(/Latest eligible · Eligible baseline/i)).toBeInTheDocument();
  });

  it("renders InvestigationDetailPage entry points (member/admin/owner vs viewer), Propose Fix prefill, and Linked Action Proposals", async () => {
    const inv = makeInvestigation({ id: INV_DONE_ID, status: "completed" });
    const linkedSummary: ActionProposalSummary = makeLinkedProposalDetail({
      snapshot_freshness: "OUTDATED",
      latest_branch_snapshot_commit_sha: "abcdef1234567890".padEnd(40, "0"),
    });
    const linkedExec = makeExecution();

    vi.spyOn(investigationService, "getInvestigation").mockResolvedValue(inv);
    vi.spyOn(investigationService, "listInvestigations").mockResolvedValue({
      items: [inv],
      total: 1,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(investigationService, "getInvestigationSteps").mockResolvedValue({
      investigation_id: INV_DONE_ID,
      status: "completed",
      job_id: null,
      job_status: "completed",
      attempt_count: 1,
      max_attempts: 2,
      execution_metadata: {},
      steps: [],
      events: [],
    });
    vi.spyOn(investigationService, "getInvestigationReport").mockResolvedValue(makeReport(inv));
    vi.spyOn(approvalService, "listProjectProposals").mockResolvedValue({
      items: [linkedSummary],
      total: 1,
      limit: 20,
      offset: 0,
    });
    vi.spyOn(approvalService, "getProposalExecution").mockResolvedValue(linkedExec);

    // 1. Member sees Create Action Proposal + Propose Fix (only on supported/partial findings) + Linked Action Proposals
    const viewMember = renderApp([`/projects/${PROJ_A_ID}/investigations/${INV_DONE_ID}`]);

    expect(
      await screen.findByRole("button", { name: "Create Action Proposal" }),
    ).toBeInTheDocument();
    // 2 Propose Fix buttons: supported & partially_supported (NOT unsupported!)
    const proposeButtons = screen.getAllByRole("button", { name: "Propose Fix" });
    expect(proposeButtons).toHaveLength(2);

    // Linked Action Proposals bidirectional traceability card
    expect(await screen.findByText(/Linked Action Proposals \(1\)/i)).toBeInTheDocument();
    expect(screen.getByText("Cap retry delay at 30 seconds in main.py")).toBeInTheDocument();
    expect(screen.getByText("PR Created")).toBeInTheDocument();
    const prLink = await screen.findByRole("link", { name: /PR #77/i });
    expect(prLink).toHaveAttribute("href", "https://github.com/acme/retry-service/pull/77");
    expect(screen.getByText(/Post-merge snapshot @ abcdef1/i)).toBeInTheDocument();

    // Click per-finding Propose Fix on the first (supported) finding -> pre-populates dialog cleanly
    fireEvent.click(proposeButtons[0]);
    expect(await screen.findByRole("heading", { name: "New Action Proposal" })).toBeInTheDocument();
    expect(
      await screen.findByDisplayValue("Fix: calculate_retry_delay omits 30s upper bound"),
    ).toBeInTheDocument();
    expect(screen.getByDisplayValue("main.py")).toBeInTheDocument();
    expect(screen.getByText(/1 finding\(s\) · 1 evidence item\(s\) selected/i)).toBeInTheDocument();
    viewMember.unmount();

    // 2. Admin and Owner also see Create Action Proposal
    for (const allowedRole of ["admin", "owner"] as const) {
      vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser(allowedRole));
      vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs(allowedRole));
      const vRole = renderApp([`/projects/${PROJ_A_ID}/investigations/${INV_DONE_ID}`]);
      expect(
        await screen.findByRole("button", { name: "Create Action Proposal" }),
      ).toBeInTheDocument();
      vRole.unmount();
    }

    // 3. Viewer CANNOT create proposals or propose fixes
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser("viewer"));
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs("viewer"));
    renderApp([`/projects/${PROJ_A_ID}/investigations/${INV_DONE_ID}`]);
    await screen.findByText(/Linked Action Proposals \(1\)/i);
    expect(screen.queryByRole("button", { name: "Create Action Proposal" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Propose Fix" })).not.toBeInTheDocument();
  });

  it("displays ApprovalsPage Linked Investigation/Standalone badges, filters by investigation, renders ProposalDetailPanel provenance, handles URL prefill/errors, and isolates org switches", async () => {
    const linkedProposal = makeLinkedProposalDetail();
    const standaloneProposal = makeLinkedProposalDetail({
      id: PROP_STANDALONE_ID,
      source_investigation_id: null,
      source_investigation_question: null,
      source_investigation_status: null,
      linked_findings_count: 0,
      linked_findings: [],
      finding_ids: [],
      evidence_references: [],
      execution_status: "NOT_EXECUTED",
      status: "PENDING_APPROVAL",
      title: "Standalone configuration update",
    });

    const invDone = makeInvestigation({ id: INV_DONE_ID, status: "completed" });
    vi.spyOn(investigationService, "listInvestigations").mockResolvedValue({
      items: [invDone],
      total: 1,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(investigationService, "getInvestigation").mockResolvedValue(invDone);
    vi.spyOn(investigationService, "getInvestigationReport").mockResolvedValue(makeReport(invDone));

    const listOrgProposalsSpy = vi
      .spyOn(approvalService, "listOrganizationProposals")
      .mockImplementation(async (orgId, params) => {
        if (orgId === ORG_B_ID) {
          return { items: [], total: 0, limit: 12, offset: 0 };
        }
        if (params?.source_investigation_id === INV_DONE_ID) {
          return { items: [linkedProposal], total: 1, limit: 12, offset: 0 };
        }
        return {
          items: [linkedProposal, standaloneProposal],
          total: 2,
          limit: 12,
          offset: 0,
        };
      });
    vi.spyOn(approvalService, "getProposalDetail").mockResolvedValue(linkedProposal);
    vi.spyOn(approvalService, "getProposalExecution").mockResolvedValue(makeExecution());

    // 1. ApprovalsPage badges, filter by source_investigation_id, ProposalDetailPanel provenance, and org switch
    const view1 = renderApp(["/approvals"]);

    await waitFor(() => {
      expect(screen.getAllByText("Linked Investigation").length).toBeGreaterThanOrEqual(2);
    });
    expect(screen.getByText("Standalone")).toBeInTheDocument();
    // ProposalDetailPanel shows question, status, linked findings, evidence, PR link
    expect(screen.getByText("Why does calculate_retry_delay exceed 30 seconds?")).toBeInTheDocument();
    expect(screen.getByText("Linked Findings (1)")).toBeInTheDocument();
    expect(screen.getByText("calculate_retry_delay omits 30s upper bound")).toBeInTheDocument();
    expect(screen.getByText("verified finding")).toBeInTheDocument();
    expect(screen.getByText(/\[E1\] main\.py:5-11/i)).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: /PR #77/i })).toHaveAttribute(
      "href",
      "https://github.com/acme/retry-service/pull/77",
    );

    // Filter by source_investigation_id
    fireEvent.change(screen.getByLabelText("Filter proposals by investigation"), {
      target: { value: INV_DONE_ID },
    });
    await waitFor(() => {
      expect(listOrgProposalsSpy).toHaveBeenCalledWith(
        ORG_A_ID,
        expect.objectContaining({ source_investigation_id: INV_DONE_ID }),
        expect.anything(),
      );
    });

    // Switch organization -> resets investigation filter and shows Beta Workspace clean empty state
    fireEvent.click(screen.getByRole("button", { name: "Switch organization" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Beta Workspace/i }));

    await waitFor(() => {
      expect(listOrgProposalsSpy).toHaveBeenCalledWith(
        ORG_B_ID,
        expect.objectContaining({ source_investigation_id: undefined, project_id: undefined }),
        expect.anything(),
      );
    });
    expect(
      await screen.findByText("No pending approval requests"),
    ).toBeInTheDocument();
    view1.unmount();

    // 2. URL-driven prefill (/approvals?create=1&projectId=...&investigationId=...&findingId=...)
    useWorkspaceStore.getState().setActiveOrganizationId(ORG_A_ID);
    const viewUrl = renderApp([
      `/approvals?create=1&projectId=${PROJ_A_ID}&investigationId=${INV_DONE_ID}&findingId=${FINDING_SUP_ID}`,
    ]);
    expect(await screen.findByRole("heading", { name: "New Action Proposal" })).toBeInTheDocument();
    expect(
      await screen.findByDisplayValue("Fix: calculate_retry_delay omits 30s upper bound"),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Source investigation")).toHaveValue(INV_DONE_ID);
    viewUrl.unmount();

    // 3. Invalid URL project/investigation handles error gracefully without crashing
    vi.spyOn(investigationService, "getInvestigation").mockRejectedValue(
      new ApiClientError("Investigation not found.", 404),
    );
    const viewInvalidProj = renderApp([
      `/approvals?create=1&projectId=00000000-0000-0000-0000-000000000000&investigationId=00000000-0000-0000-0000-000000000001`,
    ]);
    expect(
      await screen.findByText(
        /The project referenced in the URL was not found or is inaccessible/i,
      ),
    ).toBeInTheDocument();
    viewInvalidProj.unmount();

    const viewInvalidInv = renderApp([
      `/approvals?create=1&projectId=${PROJ_A_ID}&investigationId=00000000-0000-0000-0000-000000000001`,
    ]);
    expect(
      await screen.findByText(
        /Selected investigation was not found or is inaccessible in this project/i,
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create & Submit" })).toBeDisabled();
    viewInvalidInv.unmount();

    // 4. Viewer visiting ?create=1 sees read-only warning instead of create dialog
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser("viewer"));
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs("viewer"));
    const viewerView = renderApp([
      `/approvals?create=1&projectId=${PROJ_A_ID}&investigationId=${INV_DONE_ID}`,
    ]);
    expect(
      await screen.findByText(/Your current role \(viewer\) is read-only and cannot create action proposals/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "New Action Proposal" })).not.toBeInTheDocument();
    viewerView.unmount();
  });

  it("keeps Operation Provenance Links, Provenance Review summary, and POST payload synchronized across selection, removal, and multiple operations", async () => {
    const REPRO_INV_ID = "52ea25c7-58bf-4261-bcc9-e367d2df353b";
    const REPRO_FINDING_ID = "f0000000-0000-0000-0000-000000000001";
    const REPRO_INV = makeInvestigation({
      id: REPRO_INV_ID,
      status: "completed",
      repository_id: REPO_A_ID,
      snapshot_id: SNAP_NEW_ID,
      resolved_snapshot_id: SNAP_NEW_ID,
      resolved_commit_sha: COMMIT_NEW,
      question: "Why does retry delay exceed 30s?",
    });
    const reproReport: InvestigationReportResponse = {
      ...makeReport(REPRO_INV, SNAP_NEW_ID),
      findings: [
        {
          id: REPRO_FINDING_ID,
          finding_order: 1,
          title: "Implementation vs. policy discrepancy",
          finding_type: "verified_finding",
          support_status: "supported",
          severity: "high",
          confidence_score: 0.95,
          statement: "main.py omits min(..., 30) cap required by docs/retry-policy.md.",
          observed_facts: ["No cap in main.py"],
          inferred_explanations: [],
          verification_notes: "Verified against E1 and E2.",
          citations: [],
        },
      ],
      evidence: [
        {
          id: EV_1_ID,
          evidence_ref: "E1",
          document_id: "doc-1",
          document_version_id: "ver-1",
          document_chunk_id: "chk-1",
          repository_id: null,
          repository_snapshot_id: null,
          file_path: "docs/retry-policy.md",
          source_type: "uploaded_doc",
          language: "Markdown",
          start_line: 1,
          end_line: 12,
          commit_sha: null,
          git_blob_sha: null,
          excerpt: "Max delay is 30 seconds.",
          rrf_score: 0.9,
          retrieval_lanes: ["dense"],
        },
        {
          id: EV_2_ID,
          evidence_ref: "E2",
          document_id: "doc-2",
          document_version_id: "ver-2",
          document_chunk_id: "chk-2",
          repository_id: REPO_A_ID,
          repository_snapshot_id: SNAP_NEW_ID,
          file_path: "main.py",
          source_type: "repo_file",
          language: "Python",
          start_line: 5,
          end_line: 11,
          commit_sha: COMMIT_NEW,
          git_blob_sha: "5".repeat(40),
          excerpt: "return BASE_DELAY_SECONDS * (2 ** attempt)",
          rrf_score: 0.95,
          retrieval_lanes: ["dense", "lexical"],
        },
        {
          id: EV_3_ID,
          evidence_ref: "E3",
          document_id: "doc-3",
          document_version_id: "ver-3",
          document_chunk_id: "chk-3",
          repository_id: REPO_A_ID,
          repository_snapshot_id: SNAP_OLD_ID,
          file_path: "legacy.py",
          source_type: "repo_file",
          language: "Python",
          start_line: 1,
          end_line: 5,
          commit_sha: COMMIT_OLD,
          git_blob_sha: "6".repeat(40),
          excerpt: "OLD_CAP = 10",
          rrf_score: 0.6,
          retrieval_lanes: ["lexical"],
        },
      ],
    };

    vi.spyOn(investigationService, "getInvestigation").mockResolvedValue(REPRO_INV);
    vi.spyOn(investigationService, "listInvestigations").mockResolvedValue({
      items: [REPRO_INV],
      total: 1,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(investigationService, "getInvestigationSteps").mockResolvedValue({
      investigation_id: REPRO_INV_ID,
      status: "completed",
      job_id: null,
      job_status: "completed",
      attempt_count: 1,
      max_attempts: 2,
      execution_metadata: {},
      steps: [],
      events: [],
    });
    vi.spyOn(investigationService, "getInvestigationReport").mockResolvedValue(reproReport);
    vi.spyOn(approvalService, "listProjectProposals").mockResolvedValue({
      items: [],
      total: 0,
      limit: 20,
      offset: 0,
    });

    const createdResult = makeLinkedProposalDetail({
      id: "repro-prop-1",
      source_investigation_id: REPRO_INV_ID,
      status: "DRAFT",
    });
    const createSpy = vi
      .spyOn(approvalService, "createDraftProposal")
      .mockResolvedValue(createdResult);
    vi.spyOn(approvalService, "submitProposal").mockResolvedValue({
      ...createdResult,
      status: "PENDING_APPROVAL",
    });

    renderApp([`/projects/${PROJ_A_ID}/investigations/${REPRO_INV_ID}`]);

    const createButtons = await screen.findAllByRole("button", { name: "Create Action Proposal" });
    fireEvent.click(createButtons[0]);
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByRole("heading", { name: "New Action Proposal" }),
    ).toBeInTheDocument();

    // 1. Select finding & evidence E1, E2 globally; verify E3 from SNAP_OLD is disabled
    const findingLabel = (
      await within(dialog).findByText("Implementation vs. policy discrepancy")
    ).closest("label")!;
    fireEvent.click(within(findingLabel).getByRole("checkbox"));

    const e1Label = within(dialog).getByText(/docs\/retry-policy\.md:1-12/i).closest("label")!;
    const e2Label = within(dialog).getByText(/main\.py:5-11/i).closest("label")!;
    const e3Label = within(dialog).getByText(/legacy\.py:1-5/i).closest("label")!;
    fireEvent.click(within(e1Label).getByRole("checkbox"));
    fireEvent.click(within(e2Label).getByRole("checkbox"));
    expect(within(e3Label).getByRole("checkbox")).toBeDisabled();
    expect(within(e3Label).getByText(/Different snapshot/i)).toBeInTheDocument();

    // Before attaching to Operation #1, both Operation #1 & Review Summary show 0 operation provenance
    const op1Panel = within(dialog).getByTestId("file-operation-1");
    expect(within(op1Panel).getByText("No operation provenance attached")).toBeInTheDocument();
    expect(within(op1Panel).getByLabelText("Attach E1 to operation 1")).not.toBeChecked();
    expect(within(op1Panel).getByLabelText("Attach E2 to operation 1")).not.toBeChecked();

    const summary = within(dialog).getByTestId("provenance-review-summary");
    expect(summary).toHaveTextContent(
      /1 linked finding · 2 linked evidence items · 0 operations with provenance references/i,
    );

    // 2. Assign primary finding + E1 & E2 to Operation #1
    fireEvent.change(within(op1Panel).getByLabelText("File operation finding reference"), {
      target: { value: REPRO_FINDING_ID },
    });
    fireEvent.click(within(op1Panel).getByLabelText("Attach E1 to operation 1"));
    fireEvent.click(within(op1Panel).getByLabelText("Attach E2 to operation 1"));

    expect(within(op1Panel).getByText("Attached: finding + E1, E2")).toBeInTheDocument();
    expect(summary).toHaveTextContent(
      /1 linked finding · 2 linked evidence items · 1 operation with provenance references/i,
    );
    expect(summary).toHaveTextContent(
      /Finding: Implementation vs\. policy discrepancy · Evidence: E1, E2/i,
    );

    // 3. Removing global evidence E2 synchronously removes E2 from Operation #1 & updates summary
    fireEvent.click(within(e2Label).getByRole("checkbox"));
    expect(within(op1Panel).getByText("Attached: finding + E1")).toBeInTheDocument();
    expect(summary).toHaveTextContent(
      /1 linked finding · 1 linked evidence item · 1 operation with provenance references/i,
    );
    expect(summary).toHaveTextContent(
      /Finding: Implementation vs\. policy discrepancy · Evidence: E1/i,
    );

    // Re-enable global E2 and attach it again
    fireEvent.click(within(e2Label).getByRole("checkbox"));
    fireEvent.click(within(op1Panel).getByLabelText("Attach E2 to operation 1"));
    expect(summary).toHaveTextContent(
      /1 linked finding · 2 linked evidence items · 1 operation with provenance references/i,
    );

    // 4. Add a second file operation & verify independent multi-op provenance + removal cascade
    fireEvent.click(within(dialog).getByRole("button", { name: "Add File Operation" }));
    const op2Panel = within(dialog).getByTestId("file-operation-2");
    fireEvent.change(within(op2Panel).getByLabelText("Operation 2 type"), {
      target: { value: "CREATE_FILE" },
    });
    fireEvent.change(within(op2Panel).getByLabelText("Operation 2 path"), {
      target: { value: "tests/test_retry.py" },
    });
    fireEvent.change(within(op2Panel).getByLabelText("Operation 2 proposed content"), {
      target: { value: "def test_cap():\n    assert True\n" },
    });
    fireEvent.change(within(op2Panel).getByLabelText("File operation 2 finding reference"), {
      target: { value: REPRO_FINDING_ID },
    });
    fireEvent.click(within(op2Panel).getByLabelText("Attach E1 to operation 2"));

    expect(summary).toHaveTextContent(
      /1 linked finding · 2 linked evidence items · 2 operations with provenance references/i,
    );

    // Unchecking global finding synchronously clears findingRef from BOTH operations
    fireEvent.click(within(findingLabel).getByRole("checkbox"));
    expect(within(op1Panel).getByText("Attached: E1, E2")).toBeInTheDocument();
    expect(within(op2Panel).getByText("Attached: E1")).toBeInTheDocument();

    // Re-check finding and attach to Operation #1 only (leave Operation #2 with E1 only)
    fireEvent.click(within(findingLabel).getByRole("checkbox"));
    fireEvent.change(within(op1Panel).getByLabelText("File operation finding reference"), {
      target: { value: REPRO_FINDING_ID },
    });

    // Switch Operation #1 to MODIFY_FILE with valid path/blob/content and submit
    fireEvent.change(within(op1Panel).getByLabelText("Operation 1 type"), {
      target: { value: "MODIFY_FILE" },
    });
    fireEvent.change(within(op1Panel).getByLabelText("Operation 1 path"), {
      target: { value: "main.py" },
    });
    fireEvent.change(within(op1Panel).getByLabelText("Operation 1 expected blob sha"), {
      target: { value: "5".repeat(40) },
    });
    fireEvent.change(within(op1Panel).getByLabelText("Operation 1 proposed content"), {
      target: { value: "return min(BASE_DELAY_SECONDS * (2 ** attempt), 30)\n" },
    });

    expect(summary).toHaveTextContent(
      /1 linked finding · 2 linked evidence items · 2 operations with provenance references/i,
    );
    expect(summary).toHaveTextContent(
      /Op #1 \(main\.py · MODIFY_FILE\):.*Finding: Implementation vs\. policy discrepancy · Evidence: E1, E2/i,
    );
    expect(summary).toHaveTextContent(
      /Op #2 \(tests\/test_retry\.py · CREATE_FILE\):.*Finding: None · Evidence: E1/i,
    );

    fireEvent.click(within(dialog).getByRole("button", { name: "Create & Submit" }));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(
        ORG_A_ID,
        PROJ_A_ID,
        expect.objectContaining({
          source_investigation_id: REPRO_INV_ID,
          finding_ids: [REPRO_FINDING_ID],
          evidence_ids: [EV_1_ID, EV_2_ID],
          file_operations: [
            expect.objectContaining({
              path: "main.py",
              operation_type: "MODIFY_FILE",
              source_metadata: expect.objectContaining({
                finding_ref: REPRO_FINDING_ID,
                evidence_refs: ["E1", "E2"],
              }),
            }),
            expect.objectContaining({
              path: "tests/test_retry.py",
              operation_type: "CREATE_FILE",
              source_metadata: expect.objectContaining({
                finding_ref: null,
                evidence_refs: ["E1"],
              }),
            }),
          ],
        }),
      );
    });
  });
});
