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
import type {
  ActionProposalDetail,
  ActionProposalSummary,
  ProposalAuditEvent,
} from "@/types/approval";
import type { AuthenticatedUser } from "@/types/auth";
import type { MembershipRole, OrganizationSummary } from "@/types/organization";
import type { Project } from "@/types/project";
import type { Repository } from "@/types/repository";

const ORG_ID = "22222222-2222-2222-2222-222222222222";
const PROJ_ID = "33333333-3333-3333-3333-333333333333";
const REPO_ID = "44444444-4444-4444-4444-444444444444";
const INV_ID = "55555555-5555-5555-5555-555555555555";
const REVIEWER_ID = "11111111-1111-1111-1111-111111111111";
const REQUESTER_ID = "99999999-9999-9999-9999-999999999999";
const PAYLOAD_HASH = "a".repeat(64);

function makeUser(role: MembershipRole, userId = REVIEWER_ID): AuthenticatedUser {
  return {
    id: userId,
    email: `${role}@opspilot.local`,
    full_name: `${role.toUpperCase()} User`,
    is_active: true,
    created_at: "2026-12-24T00:00:00Z",
    organizations: [
      {
        organization_id: ORG_ID,
        organization_name: "Acme Engineering",
        organization_slug: "acme-engineering",
        role,
      },
    ],
  };
}

function makeOrgs(role: MembershipRole): OrganizationSummary[] {
  return [
    {
      id: ORG_ID,
      name: "Acme Engineering",
      slug: "acme-engineering",
      role,
      project_count: 1,
      created_at: "2026-12-24T00:00:00Z",
      updated_at: "2026-12-24T00:00:00Z",
    },
  ];
}

const PROJECTS: Project[] = [
  {
    id: PROJ_ID,
    organization_id: ORG_ID,
    name: "Core Auth",
    slug: "core-auth",
    description: "Authentication service",
    status: "active",
    created_at: "2026-12-24T00:00:00Z",
    updated_at: "2026-12-24T00:00:00Z",
  },
];

const REPOS: Repository[] = [
  {
    id: REPO_ID,
    organization_id: ORG_ID,
    project_id: PROJ_ID,
    integration_id: null,
    connected_by_user_id: null,
    github_repo_id: 101,
    owner_name: "acme",
    repo_name: "auth-service",
    full_name: "acme/auth-service",
    default_branch: "main",
    is_private: true,
    html_url: "https://github.com/acme/auth-service",
    description: "Auth API",
    index_status: "ready",
    last_indexed_commit_sha: "b".repeat(40),
    last_error_message: null,
    last_synced_at: "2026-12-24T00:00:00Z",
    created_at: "2026-12-24T00:00:00Z",
    updated_at: "2026-12-24T00:00:00Z",
  },
];

function makeProposalDetail(overrides: Partial<ActionProposalDetail> = {}): ActionProposalDetail {
  return {
    id: "77777777-7777-7777-7777-777777777777",
    organization_id: ORG_ID,
    project_id: PROJ_ID,
    repository_id: REPO_ID,
    repository_full_name: "acme/auth-service",
    requested_by_user_id: REQUESTER_ID,
    requester_email: "member@opspilot.local",
    requester_full_name: "Member Requester",
    source_investigation_id: INV_ID,
    source_snapshot_id: "66666666-6666-6666-6666-666666666666",
    source_snapshot_branch: "main",
    source_snapshot_status: "complete",
    latest_branch_snapshot_id: "66666666-6666-6666-6666-666666666666",
    latest_branch_snapshot_commit_sha: "b".repeat(40),
    snapshot_freshness: "CURRENT",
    baseline_eligible: true,
    baseline_eligibility_reason: null,
    action_type: "MODIFY_FILE",
    title: "Enforce audience check in verify_token",
    description: "Adds explicit audience check grounded in E1.",
    target_branch: "main",
    base_commit_sha: "b".repeat(40),
    payload_schema_version: "1.0",
    payload_sha256: PAYLOAD_HASH,
    status: "PENDING_APPROVAL",
    submitted_at: "2026-12-24T10:00:00Z",
    expires_at: "2026-12-27T10:00:00Z",
    reviewed_by_user_id: null,
    reviewer_email: null,
    reviewed_at: null,
    decision_comment: null,
    approved_payload_sha256: null,
    cancelled_by_user_id: null,
    cancelled_at: null,
    cancellation_reason: null,
    stale_at: null,
    stale_reason: null,
    execution_status: "NOT_EXECUTED",
    integrity_verified: true,
    file_counts: { added: 1, modified: 1, deleted: 1, total_operations: 3 },
    created_at: "2026-12-24T09:55:00Z",
    updated_at: "2026-12-24T10:00:00Z",
    file_operations: [
      {
        path: "src/auth.py",
        operation_type: "MODIFY_FILE",
        expected_blob_sha: "c".repeat(40),
        proposed_content: "def verify_token(aud):\n    return aud == 'opspilot'\n",
        unified_diff: "--- a/src/auth.py\n+++ b/src/auth.py\n@@ -1 +1 @@\n+aud == 'opspilot'",
        source_metadata: {
          summary: "Check aud claim",
          language: "python",
          finding_ref: null,
          evidence_refs: ["E1"],
        },
      },
    ],
    pull_request: null,
    finding_ids: [],
    evidence_references: [
      {
        evidence_id: "88888888-8888-8888-8888-888888888888",
        evidence_ref: "E1",
        document_id: "12121212-1212-1212-1212-121212121212",
        document_version_id: "13131313-1313-1313-1313-131313131313",
        repository_id: REPO_ID,
        repository_snapshot_id: "66666666-6666-6666-6666-666666666666",
        file_path: "src/auth.py",
        start_line: 10,
        end_line: 24,
        commit_sha: "b".repeat(40),
        git_blob_sha: "c".repeat(40),
      },
    ],
    canonical_payload_snapshot: '{"action_type":"MODIFY_FILE"}',
    integrity_error: null,
    execution_notice: "Proposal governance only.",
    ...overrides,
  };
}

const AUDIT_EVENTS: ProposalAuditEvent[] = [
  {
    id: "aa000000-0000-0000-0000-000000000001",
    organization_id: ORG_ID,
    project_id: PROJ_ID,
    proposal_id: "77777777-7777-7777-7777-777777777777",
    sequence_no: 1,
    event_type: "CREATED",
    actor_user_id: REQUESTER_ID,
    actor_email: "member@opspilot.local",
    previous_status: null,
    new_status: "DRAFT",
    payload_sha256: PAYLOAD_HASH,
    decision_metadata_json: {},
    created_at: "2026-12-24T09:55:00Z",
  },
  {
    id: "aa000000-0000-0000-0000-000000000002",
    organization_id: ORG_ID,
    project_id: PROJ_ID,
    proposal_id: "77777777-7777-7777-7777-777777777777",
    sequence_no: 2,
    event_type: "SUBMITTED",
    actor_user_id: REQUESTER_ID,
    actor_email: "member@opspilot.local",
    previous_status: "DRAFT",
    new_status: "PENDING_APPROVAL",
    payload_sha256: PAYLOAD_HASH,
    decision_metadata_json: {},
    created_at: "2026-12-24T10:00:00Z",
  },
];

function renderApprovals() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  function Outlet() {
    return useRoutes(routes);
  }
  return render(
    <QueryClientProvider client={queryClient}>
      <MotionConfig reducedMotion="user">
        <MemoryRouter initialEntries={["/approvals"]}>
          <Outlet />
        </MemoryRouter>
      </MotionConfig>
    </QueryClientProvider>,
  );
}

describe("Task 10 Milestone 1 Approval Governance Workspace", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useWorkspaceStore.getState().clearActiveOrganization();
    vi.spyOn(healthService, "fetchHealth").mockResolvedValue({
      status: "ok",
      service: "OpsPilot API",
      version: "0.1.0",
      environment: "test",
    });
    vi.spyOn(projectService, "listProjects").mockResolvedValue({
      items: PROJECTS,
      total: 1,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(repositoryService, "listProjectRepositories").mockResolvedValue({
      items: REPOS,
      total: 1,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(investigationService, "listRepositorySnapshots").mockResolvedValue({
      items: [
        {
          id: "66666666-6666-6666-6666-666666666666",
          organization_id: ORG_ID,
          project_id: PROJ_ID,
          repository_id: REPO_ID,
          branch_name: "main",
          commit_sha: "b".repeat(40),
          tree_sha: "c".repeat(40),
          status: "complete",
          file_count: 12,
          expected_file_count: 12,
          created_at: "2026-12-24T12:00:00Z",
        },
      ],
      total: 1,
      limit: 20,
      offset: 0,
    });
    vi.spyOn(ingestionService, "listRepositorySyncJobs").mockResolvedValue({
      items: [],
      total: 0,
      limit: 5,
      offset: 0,
    });
    vi.spyOn(investigationService, "listInvestigations").mockResolvedValue({
      items: [],
      total: 0,
      limit: 100,
      offset: 0,
    });
  });

  it("displays proposal detail, payload SHA-256 verification, evidence refs, and executes hash-bound approval showing Approved — execution has not occurred.", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser("owner", REVIEWER_ID));
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs("owner"));

    const pendingDetail = makeProposalDetail();
    const approvedDetail = makeProposalDetail({
      status: "APPROVED",
      reviewed_by_user_id: REVIEWER_ID,
      reviewer_email: "owner@opspilot.local",
      reviewed_at: "2026-12-24T11:00:00Z",
      decision_comment: "Looks safe against E1",
      approved_payload_sha256: PAYLOAD_HASH,
    });

    const summary: ActionProposalSummary = pendingDetail;
    const listSpy = vi.spyOn(approvalService, "listOrganizationProposals").mockResolvedValue({
      items: [summary],
      total: 1,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(approvalService, "getProposalDetail").mockResolvedValue(pendingDetail);
    vi.spyOn(approvalService, "listProposalAuditEvents").mockResolvedValue({
      items: AUDIT_EVENTS,
      total: 2,
      limit: 100,
      offset: 0,
    });
    const approveSpy = vi.spyOn(approvalService, "approveProposal").mockImplementation(async () => {
      listSpy.mockResolvedValueOnce({
        items: [approvedDetail],
        total: 1,
        limit: 12,
        offset: 0,
      });
      return approvedDetail;
    });

    renderApprovals();

    expect(
      await screen.findByRole("heading", { name: "Enforce audience check in verify_token" }),
    ).toBeInTheDocument();
    expect(screen.getByText("SHA-256 Verified")).toBeInTheDocument();
    expect(screen.getByText("+1 added")).toBeInTheDocument();
    expect(screen.getByText("~1 modified")).toBeInTheDocument();
    expect(screen.getByText("-1 deleted")).toBeInTheDocument();
    expect(screen.getByText(/\[E1\] src\/auth\.py:10-24/)).toBeInTheDocument();
    expect(screen.getByText("CREATED")).toBeInTheDocument();
    expect(screen.getByText("SUBMITTED")).toBeInTheDocument();

    // Open approval confirmation dialog showing exact hash
    fireEvent.click(screen.getByRole("button", { name: "Approve Proposal" }));
    expect(
      await screen.findByRole("heading", { name: "Confirm Proposal Approval" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/authorizes ONLY the exact reviewed payload SHA-256/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Decision comment"), {
      target: { value: "Looks safe against E1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm Approve Hash" }));

    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith(
        ORG_ID,
        PROJ_ID,
        pendingDetail.id,
        { expected_payload_sha256: PAYLOAD_HASH, comment: "Looks safe against E1" },
        expect.stringContaining("ui-approve-"),
      );
    });

    expect(await screen.findByText("Approved — execution has not occurred.")).toBeInTheDocument();
  });

  it("supports proposal creation, rejection, self-approval ban, viewer restrictions, and expired/stale badges", async () => {
    // 1. Owner who requested the proposal sees separation-of-duties block and CANNOT approve
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser("owner", REQUESTER_ID));
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs("owner"));

    const selfProposal = makeProposalDetail({ requested_by_user_id: REQUESTER_ID });
    vi.spyOn(approvalService, "listOrganizationProposals").mockResolvedValue({
      items: [selfProposal],
      total: 1,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(approvalService, "getProposalDetail").mockResolvedValue(selfProposal);
    vi.spyOn(approvalService, "listProposalAuditEvents").mockResolvedValue({
      items: AUDIT_EVENTS,
      total: 2,
      limit: 100,
      offset: 0,
    });
    const createSpy = vi
      .spyOn(approvalService, "createDraftProposal")
      .mockResolvedValue(makeProposalDetail({ id: "99991111-1111-1111-1111-111111111111", status: "DRAFT" }));
    const submitSpy = vi
      .spyOn(approvalService, "submitProposal")
      .mockResolvedValue(makeProposalDetail({ id: "99991111-1111-1111-1111-111111111111", status: "PENDING_APPROVAL" }));

    const { unmount } = renderApprovals();

    expect(
      await screen.findByText(/Separation of duties: you requested this proposal and cannot approve it yourself/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve Proposal" })).not.toBeInTheDocument();

    // Open New Proposal modal & submit
    fireEvent.click(screen.getByRole("button", { name: "New Proposal" }));
    expect(await screen.findByRole("heading", { name: "New Action Proposal" })).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText(/Enforce strict audience validation/i), {
      target: { value: "Add audit helper" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Describe the proposed change/i), {
      target: { value: "Adds audit helper file" },
    });
    fireEvent.change(screen.getByPlaceholderText("40-char commit SHA"), {
      target: { value: "b".repeat(40) },
    });
    fireEvent.change(screen.getByPlaceholderText("backend/app/core/security.py"), {
      target: { value: "src/helper.py" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Full normalized UTF-8 file content/i), {
      target: { value: "def helper():\n    return 1\n" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create & Submit" }));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(
        ORG_ID,
        PROJ_ID,
        expect.objectContaining({
          source_snapshot_id: "66666666-6666-6666-6666-666666666666",
          target_branch: "main",
        }),
      );
      expect(submitSpy).toHaveBeenCalledTimes(1);
    });
    unmount();

    // 2. Viewer sees read-only view (no New Proposal, no Approve/Reject) + STALE / EXPIRED banners
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser("viewer", REVIEWER_ID));
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs("viewer"));
    const staleProposal = makeProposalDetail({
      status: "STALE",
      stale_reason: "Target blob SHA changed in newer snapshot",
      integrity_verified: false,
      integrity_error: "Payload SHA-256 mismatch detected.",
    });
    vi.spyOn(approvalService, "listOrganizationProposals").mockResolvedValue({
      items: [staleProposal],
      total: 1,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(approvalService, "getProposalDetail").mockResolvedValue(staleProposal);

    const view2 = renderApprovals();
    expect(await screen.findByText(/Proposal marked STALE/i)).toBeInTheDocument();
    expect(screen.getByText("Integrity Mismatch")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New Proposal" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve Proposal" })).not.toBeInTheDocument();
    view2.unmount();

    // 3. Admin rejection workflow on pending proposal + EXPIRED status presentation
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser("admin", REVIEWER_ID));
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs("admin"));
    const pending2 = makeProposalDetail();
    const rejected2 = makeProposalDetail({ status: "REJECTED", decision_comment: "Needs tests" });
    vi.spyOn(approvalService, "listOrganizationProposals").mockResolvedValue({
      items: [pending2],
      total: 1,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(approvalService, "getProposalDetail").mockResolvedValue(pending2);
    const rejectSpy = vi.spyOn(approvalService, "rejectProposal").mockResolvedValue(rejected2);

    renderApprovals();
    fireEvent.click(await screen.findByRole("button", { name: "Reject Proposal" }));
    fireEvent.change(await screen.findByLabelText("Decision comment"), {
      target: { value: "Needs tests" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm Reject" }));

    await waitFor(() => {
      expect(rejectSpy).toHaveBeenCalledWith(
        ORG_ID,
        PROJ_ID,
        pending2.id,
        { expected_payload_sha256: PAYLOAD_HASH, comment: "Needs tests" },
        expect.stringContaining("ui-reject-"),
      );
    });
  });

  it("displays snapshot provenance & freshness and blocks submission on outdated or unknown-branch snapshots", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser("member", REQUESTER_ID));
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs("member"));

    const outdatedDraft = makeProposalDetail({
      status: "DRAFT",
      submitted_at: null,
      canonical_payload_snapshot: null,
      source_snapshot_branch: "main",
      latest_branch_snapshot_id: "66666666-6666-6666-6666-666666666699",
      latest_branch_snapshot_commit_sha: "f".repeat(40),
      snapshot_freshness: "OUTDATED",
      baseline_eligible: false,
      baseline_eligibility_reason:
        "Newer complete snapshot 'ffffffff' exists on branch 'main'. Regenerate the proposal against the latest snapshot before submitting.",
    });
    vi.spyOn(approvalService, "listOrganizationProposals").mockResolvedValue({
      items: [outdatedDraft],
      total: 1,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(approvalService, "getProposalDetail").mockResolvedValue(outdatedDraft);
    vi.spyOn(approvalService, "listProposalAuditEvents").mockResolvedValue({
      items: [],
      total: 0,
      limit: 100,
      offset: 0,
    });

    // Legacy unknown-branch snapshot is ineligible and superseded snapshot cannot submit
    vi.spyOn(investigationService, "listRepositorySnapshots").mockResolvedValue({
      items: [
        {
          id: "66666666-6666-6666-6666-666666666601",
          organization_id: ORG_ID,
          project_id: PROJ_ID,
          repository_id: REPO_ID,
          branch_name: null,
          commit_sha: "d".repeat(40),
          tree_sha: "e".repeat(40),
          status: "complete",
          file_count: 10,
          expected_file_count: 10,
          created_at: "2026-12-24T12:00:00Z",
        },
      ],
      total: 1,
      limit: 20,
      offset: 0,
    });

    renderApprovals();

    expect(await screen.findByText(/OUTDATED · Ineligible/i)).toBeInTheDocument();
    expect(screen.getByText(/Regenerate the proposal against the latest snapshot/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Submit for Approval" })).toBeDisabled();

    // Open New Proposal modal with only a legacy unknown-branch snapshot -> blocked
    fireEvent.click(screen.getByRole("button", { name: "New Proposal" }));
    expect(await screen.findByText(/Unknown branch \(Legacy\) · Ineligible/i)).toBeInTheDocument();
    expect(screen.getByText(/Legacy snapshot lacks branch provenance/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create & Submit" })).toBeDisabled();
  });

  it("blocks proposal creation and submission when a newer INCOMPLETE snapshot exists on the branch", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser("member", REQUESTER_ID));
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs("member"));

    const incompleteNewerDraft = makeProposalDetail({
      status: "DRAFT",
      submitted_at: null,
      canonical_payload_snapshot: null,
      source_snapshot_branch: "main",
      latest_branch_snapshot_id: "66666666-6666-6666-6666-666666666688",
      latest_branch_snapshot_commit_sha: "e".repeat(40),
      snapshot_freshness: "INCOMPLETE_NEWER",
      baseline_eligible: false,
      baseline_eligibility_reason:
        "Latest snapshot 'eeeeeeee' on branch 'main' is incomplete; older complete snapshots cannot be used. Retry synchronization and regenerate the proposal against a complete snapshot.",
    });
    vi.spyOn(approvalService, "listOrganizationProposals").mockResolvedValue({
      items: [incompleteNewerDraft],
      total: 1,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(approvalService, "getProposalDetail").mockResolvedValue(incompleteNewerDraft);
    vi.spyOn(approvalService, "listProposalAuditEvents").mockResolvedValue({
      items: [],
      total: 0,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(investigationService, "listRepositorySnapshots").mockResolvedValue({
      items: [
        {
          id: "66666666-6666-6666-6666-666666666688",
          organization_id: ORG_ID,
          project_id: PROJ_ID,
          repository_id: REPO_ID,
          branch_name: "main",
          commit_sha: "e".repeat(40),
          tree_sha: "f".repeat(40),
          status: "incomplete",
          file_count: 10,
          expected_file_count: 12,
          created_at: "2026-12-25T12:00:00Z",
        },
        {
          id: "66666666-6666-6666-6666-666666666666",
          organization_id: ORG_ID,
          project_id: PROJ_ID,
          repository_id: REPO_ID,
          branch_name: "main",
          commit_sha: "b".repeat(40),
          tree_sha: "c".repeat(40),
          status: "complete",
          file_count: 12,
          expected_file_count: 12,
          created_at: "2026-12-24T12:00:00Z",
        },
      ],
      total: 2,
      limit: 20,
      offset: 0,
    });

    renderApprovals();

    expect(
      await screen.findByText(/INCOMPLETE_NEWER · Newer sync incomplete · Ineligible/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Submit for Approval" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "New Proposal" }));
    expect(await screen.findByText(/^Incomplete · Ineligible$/)).toBeInTheDocument();
    expect(
      screen.getByText(/Selected snapshot is incomplete and cannot anchor a proposal/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create & Submit" })).toBeDisabled();

    // Even switching manually to the older complete snapshot must remain blocked
    const select = screen.getByLabelText("Baseline snapshot");
    fireEvent.change(select, {
      target: { value: "66666666-6666-6666-6666-666666666666" },
    });
    expect(await screen.findByText(/Incomplete newer · Ineligible/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Older complete snapshots cannot be used; retry synchronization/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create & Submit" })).toBeDisabled();
  });

  it("blocks proposal creation and approval when repository synchronization is active", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser("owner", REVIEWER_ID));
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs("owner"));

    const syncingPending = makeProposalDetail({
      status: "PENDING_APPROVAL",
      snapshot_freshness: "SYNC_INPROGRESS",
      baseline_eligible: false,
      baseline_eligibility_reason:
        "Repository synchronization is currently in progress. Wait for synchronization to complete before submitting or approving.",
    });
    vi.spyOn(approvalService, "listOrganizationProposals").mockResolvedValue({
      items: [syncingPending],
      total: 1,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(approvalService, "getProposalDetail").mockResolvedValue(syncingPending);
    vi.spyOn(approvalService, "listProposalAuditEvents").mockResolvedValue({
      items: AUDIT_EVENTS,
      total: 2,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(ingestionService, "listRepositorySyncJobs").mockResolvedValue({
      items: [
        {
          id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
          organization_id: ORG_ID,
          project_id: PROJ_ID,
          repository_id: REPO_ID,
          document_id: null,
          job_type: "repo_sync",
          status: "running",
          target_commit_sha: null,
          force_sync: false,
          total_items: 12,
          processed_items: 4,
          skipped_items: 0,
          failed_items: 0,
          attempt_count: 1,
          max_attempts: 3,
          error_code: null,
          error_message: null,
          created_at: "2026-12-25T12:05:00Z",
          started_at: "2026-12-25T12:05:01Z",
          completed_at: null,
          updated_at: "2026-12-25T12:05:01Z",
        },
      ],
      total: 1,
      limit: 5,
      offset: 0,
    });

    renderApprovals();

    expect(
      await screen.findByText(/SYNC_INPROGRESS · Sync running · Ineligible/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve Proposal" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "New Proposal" }));
    expect(await screen.findByText(/Sync in progress · Ineligible/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Wait for sync to finish before creating or submitting a proposal/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create & Submit" })).toBeDisabled();
  });

  it("supports controlled execution confirmation dialog, cancel queued, PR link on SUCCEEDED, and NEEDS_RECONCILIATION retry", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(makeUser("owner", REVIEWER_ID));
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(makeOrgs("owner"));

    const approvedProposal = makeProposalDetail({
      status: "APPROVED",
      reviewed_by_user_id: REVIEWER_ID,
      reviewer_email: "owner@opspilot.local",
      reviewed_at: "2026-12-24T11:00:00Z",
      approved_payload_sha256: PAYLOAD_HASH,
      execution_status: "NOT_EXECUTED",
      execution: null,
    });

    const queuedExecution = {
      id: "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
      organization_id: ORG_ID,
      project_id: PROJ_ID,
      proposal_id: approvedProposal.id,
      repository_id: REPO_ID,
      requested_by_user_id: REVIEWER_ID,
      requester_email: "owner@opspilot.local",
      approved_payload_sha256: PAYLOAD_HASH,
      idempotency_key: "ui-exec-key",
      status: "QUEUED" as const,
      current_stage: "QUEUED" as const,
      attempt_count: 0,
      started_at: null,
      completed_at: null,
      failure_code: null,
      failure_message: null,
      github_repository_id: 101,
      github_branch_name: `opspilot/proposal-${approvedProposal.id}-${PAYLOAD_HASH.slice(0, 12)}`,
      target_branch: "main",
      base_commit_sha: "b".repeat(40),
      resulting_tree_sha: null,
      resulting_commit_sha: null,
      created_pull_request_number: null,
      pull_request_url: null,
      remote_verification_json: {},
      last_reconciled_at: null,
      cancelled_by_user_id: null,
      cancelled_at: null,
      cancellation_reason: null,
      created_at: "2026-12-26T10:00:00Z",
      updated_at: "2026-12-26T10:00:00Z",
    };

    const succeededExecution = {
      ...queuedExecution,
      status: "SUCCEEDED" as const,
      current_stage: "COMPLETED" as const,
      attempt_count: 1,
      resulting_tree_sha: "d".repeat(40),
      resulting_commit_sha: "e".repeat(40),
      created_pull_request_number: 42,
      pull_request_url: "https://github.com/acme/auth-service/pull/42",
    };

    const listSpy = vi.spyOn(approvalService, "listOrganizationProposals").mockResolvedValue({
      items: [approvedProposal],
      total: 1,
      limit: 12,
      offset: 0,
    });
    const detailSpy = vi
      .spyOn(approvalService, "getProposalDetail")
      .mockResolvedValue(approvedProposal);
    vi.spyOn(approvalService, "listProposalAuditEvents").mockResolvedValue({
      items: AUDIT_EVENTS,
      total: 2,
      limit: 100,
      offset: 0,
    });
    const execGetSpy = vi
      .spyOn(approvalService, "getProposalExecution")
      .mockResolvedValue(queuedExecution);
    vi.spyOn(approvalService, "listExecutionAuditEvents").mockResolvedValue({
      items: [
        {
          id: "bb000000-0000-0000-0000-000000000001",
          organization_id: ORG_ID,
          project_id: PROJ_ID,
          execution_id: queuedExecution.id,
          proposal_id: approvedProposal.id,
          sequence_no: 1,
          event_type: "EXECUTION_REQUESTED",
          actor_user_id: REVIEWER_ID,
          actor_email: "owner@opspilot.local",
          previous_status: null,
          new_status: "QUEUED",
          previous_stage: null,
          new_stage: "QUEUED",
          approved_payload_sha256: PAYLOAD_HASH,
          metadata_json: {},
          created_at: "2026-12-26T10:00:00Z",
        },
      ],
      total: 1,
      limit: 100,
      offset: 0,
    });

    const executeSpy = vi
      .spyOn(approvalService, "executeProposal")
      .mockImplementation(async () => {
        const updatedDetail = {
          ...approvedProposal,
          execution_status: "QUEUED" as const,
          execution: queuedExecution,
        };
        listSpy.mockResolvedValue({
          items: [updatedDetail],
          total: 1,
          limit: 12,
          offset: 0,
        });
        detailSpy.mockResolvedValue(updatedDetail);
        return queuedExecution;
      });
    const cancelSpy = vi
      .spyOn(approvalService, "cancelProposalExecution")
      .mockResolvedValue({ ...queuedExecution, status: "CANCELLED" });

    const { unmount } = renderApprovals();

    const execBtn = await screen.findByRole("button", { name: "Execute Approved Proposal" });
    fireEvent.click(execBtn);

    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByRole("heading", { name: "Confirm Controlled GitHub Execution" }),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText(/never pushes directly to main/i),
    ).toBeInTheDocument();
    expect(within(dialog).getByText(PAYLOAD_HASH)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Confirm & Queue Execution" }));

    await waitFor(() => {
      expect(executeSpy).toHaveBeenCalledWith(
        ORG_ID,
        PROJ_ID,
        approvedProposal.id,
        { expected_payload_sha256: PAYLOAD_HASH },
        expect.stringContaining("ui-exec-"),
      );
    });

    // Queued execution shows Cancel Queued Execution control.
    const cancelExecBtn = await screen.findByRole("button", { name: "Cancel Queued Execution" });
    fireEvent.click(cancelExecBtn);
    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith(
        ORG_ID,
        PROJ_ID,
        approvedProposal.id,
        expect.objectContaining({ reason: expect.any(String) }),
      );
    });
    unmount();

    // SUCCEEDED execution renders dedicated branch, commit SHA, and PR #42 link.
    const succeededDetail = {
      ...approvedProposal,
      execution_status: "SUCCEEDED" as const,
      execution: succeededExecution,
    };
    listSpy.mockResolvedValue({ items: [succeededDetail], total: 1, limit: 12, offset: 0 });
    detailSpy.mockResolvedValue(succeededDetail);
    execGetSpy.mockResolvedValue(succeededExecution);

    const view2 = renderApprovals();
    expect(
      await screen.findByText(/Pull Request Created & Remotely Verified/i),
    ).toBeInTheDocument();
    const prLink = screen.getByRole("link", { name: /PR #42/i });
    expect(prLink).toHaveAttribute("href", "https://github.com/acme/auth-service/pull/42");
    expect(prLink).toHaveAttribute("rel", "noopener noreferrer");
    view2.unmount();

    // NEEDS_RECONCILIATION renders warning and triggers retryProposalExecution cleanly.
    const reconcileExecution = {
      ...queuedExecution,
      status: "NEEDS_RECONCILIATION" as const,
      current_stage: "BRANCH_CREATED" as const,
      attempt_count: 1,
      resulting_tree_sha: "d".repeat(40),
      resulting_commit_sha: "e".repeat(40),
      failure_code: "ambiguous_pr_creation",
      failure_message: "Network interruption while opening PR.",
    };
    const reconcileDetail = {
      ...approvedProposal,
      execution_status: "NEEDS_RECONCILIATION" as const,
      execution: reconcileExecution,
    };
    listSpy.mockResolvedValue({ items: [reconcileDetail], total: 1, limit: 12, offset: 0 });
    detailSpy.mockResolvedValue(reconcileDetail);
    execGetSpy.mockResolvedValue(reconcileExecution);
    const retrySpy = vi
      .spyOn(approvalService, "retryProposalExecution")
      .mockResolvedValue({ ...reconcileExecution, status: "QUEUED" });

    renderApprovals();
    expect(
      await screen.findByText(/Manual Reconciliation or Staged Retry Required/i),
    ).toBeInTheDocument();
    const retryBtn = screen.getByRole("button", { name: "Resume & Reconcile" });
    fireEvent.click(retryBtn);
    await waitFor(() => {
      expect(retrySpy).toHaveBeenCalledWith(ORG_ID, PROJ_ID, approvedProposal.id, {
        expected_payload_sha256: PAYLOAD_HASH,
      });
    });
  });
});
