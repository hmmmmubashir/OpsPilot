import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MotionConfig } from "framer-motion";
import { MemoryRouter, useRoutes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { routes } from "@/router";
import * as authService from "@/services/authService";
import * as documentService from "@/services/documentService";
import * as healthService from "@/services/healthService";
import * as ingestionService from "@/services/ingestionService";
import * as integrationService from "@/services/integrationService";
import * as organizationService from "@/services/organizationService";
import * as projectService from "@/services/projectService";
import * as repositoryService from "@/services/repositoryService";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import { ApiClientError } from "@/types/api";
import type { AuthenticatedUser } from "@/types/auth";
import type { DocumentDetail, ProjectDocument } from "@/types/document";
import {
  MAX_DOCUMENT_UPLOAD_BYTES,
  type DocumentUploadResponse,
} from "@/types/document";
import type { IngestionJob, SyncedRepositoryFile } from "@/types/ingestion";
import type { Integration } from "@/types/integration";
import type { OrganizationSummary } from "@/types/organization";
import type { Project } from "@/types/project";
import type { Repository } from "@/types/repository";

const ORG_A_ID = "11111111-1111-1111-1111-111111111111";
const ORG_B_ID = "22222222-2222-2222-2222-222222222222";
const PROJ_A_ID = "aaaa1111-1111-1111-1111-111111111111";
const REPO_A_ID = "cccc1111-1111-1111-1111-111111111111";
const INTEG_A_ID = "bbbb1111-1111-1111-1111-111111111111";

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
    project_count: 0,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  },
];

const USER: AuthenticatedUser = {
  id: "99999999-9999-9999-9999-999999999999",
  email: "owner@acme.dev",
  full_name: "Workspace Owner",
  is_active: true,
  created_at: "2026-12-01T00:00:00Z",
  organizations: ORGS.map((org) => ({
    organization_id: org.id,
    organization_name: org.name,
    organization_slug: org.slug,
    role: org.role,
  })),
};

const INTEG_A: Integration = {
  id: INTEG_A_ID,
  organization_id: ORG_A_ID,
  provider: "github",
  installation_id: 50001,
  external_account_id: 701,
  external_account_login: "acme-gh",
  external_account_type: "Organization",
  repository_selection: "selected",
  permissions: { contents: "read", metadata: "read" },
  status: "active",
  last_validated_at: "2026-12-20T10:00:00Z",
  repository_count: 1,
  created_at: "2026-12-19T00:00:00Z",
  updated_at: "2026-12-20T10:00:00Z",
};

const PROJECT_A: Project = {
  id: PROJ_A_ID,
  organization_id: ORG_A_ID,
  name: "Core Platform",
  slug: "core-platform",
  description: "Primary backend APIs",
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

const SYNCED_FILES: SyncedRepositoryFile[] = [
  {
    id: "f1111111-1111-1111-1111-111111111111",
    organization_id: ORG_A_ID,
    project_id: PROJ_A_ID,
    repository_id: REPO_A_ID,
    file_path: "backend/app/main.py",
    title: "main.py",
    mime_type: "text/x-python",
    language: "Python",
    status: "extracted",
    last_commit_sha: "abc1234567890def",
    error_code: null,
    error_message: null,
    created_at: "2026-12-20T11:30:00Z",
    updated_at: "2026-12-20T11:30:00Z",
    current_version: {
      id: "v1111111-1111-1111-1111-111111111111",
      version_number: 2,
      content_hash: "deadbeef1234",
      git_blob_sha: "gitblob123",
      commit_sha: "abc1234567890def",
      last_seen_commit_sha: "abc1234567890def",
      size_bytes: 2048,
      line_count: 68,
      is_pinned: false,
      created_at: "2026-12-20T11:30:00Z",
    },
  },
];

const DOC_EXTRACTED: ProjectDocument = {
  id: "d1111111-1111-1111-1111-111111111111",
  organization_id: ORG_A_ID,
  project_id: PROJ_A_ID,
  repository_id: null,
  source_type: "uploaded_doc",
  title: "Redis Failover Runbook",
  filename: "redis-failover.md",
  mime_type: "text/markdown",
  language: "Markdown",
  file_size_bytes: 5120,
  raw_file_sha256: "rawsha111",
  status: "extracted",
  last_commit_sha: null,
  error_code: null,
  error_message: null,
  created_by_user_id: USER.id,
  created_at: "2026-12-20T12:00:00Z",
  updated_at: "2026-12-20T12:01:00Z",
  current_version: {
    id: "dv111111-1111-1111-1111-111111111111",
    version_number: 1,
    content_hash: "9988776655443322",
    git_blob_sha: null,
    commit_sha: null,
    last_seen_commit_sha: null,
    size_bytes: 4900,
    line_count: 140,
    page_count: null,
    is_pinned: true,
    created_at: "2026-12-20T12:01:00Z",
  },
};

const DOC_FAILED: ProjectDocument = {
  id: "d2222222-2222-2222-2222-222222222222",
  organization_id: ORG_A_ID,
  project_id: PROJ_A_ID,
  repository_id: null,
  source_type: "uploaded_doc",
  title: "Scanned Architecture Scan",
  filename: "scanned.pdf",
  mime_type: "application/pdf",
  language: "PDF",
  file_size_bytes: 94000,
  raw_file_sha256: "rawsha222",
  status: "failed",
  last_commit_sha: null,
  error_code: "pdf_no_extractable_text",
  error_message: "PDF contains no extractable text; OCR is not enabled.",
  created_by_user_id: USER.id,
  created_at: "2026-12-20T12:05:00Z",
  updated_at: "2026-12-20T12:05:10Z",
  current_version: null,
};

function makeJob(overrides: Partial<IngestionJob> = {}): IngestionJob {
  return {
    id: "j1111111-1111-1111-1111-111111111111",
    organization_id: ORG_A_ID,
    project_id: PROJ_A_ID,
    repository_id: REPO_A_ID,
    document_id: null,
    job_type: "repo_sync",
    status: "completed",
    target_commit_sha: "abc1234567890def",
    force_sync: false,
    total_items: 12,
    processed_items: 10,
    skipped_items: 2,
    failed_items: 0,
    attempt_count: 1,
    max_attempts: 3,
    error_code: null,
    error_message: null,
    created_at: "2026-12-20T11:29:00Z",
    started_at: "2026-12-20T11:29:05Z",
    completed_at: "2026-12-20T11:30:00Z",
    updated_at: "2026-12-20T11:30:00Z",
    ...overrides,
  };
}

function TestIngestionApp({ initialEntries = [`/projects/${PROJ_A_ID}`] }: { initialEntries?: string[] }) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  function OutletRoutes() {
    return useRoutes(routes);
  }

  return (
    <QueryClientProvider client={queryClient}>
      <MotionConfig reducedMotion="user">
        <MemoryRouter initialEntries={initialEntries}>
          <OutletRoutes />
        </MemoryRouter>
      </MotionConfig>
    </QueryClientProvider>
  );
}

describe("Milestone 4 Ingestion UI, Repository Sync Controls & Documentation Manager", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useWorkspaceStore.getState().clearActiveOrganization();

    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(USER);
    vi.spyOn(healthService, "fetchHealth").mockResolvedValue({
      status: "ok",
      service: "OpsPilot API",
      version: "0.1.0",
      environment: "test",
    });
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(ORGS);
    vi.spyOn(projectService, "listProjects").mockImplementation(async (orgId) =>
      orgId === ORG_A_ID
        ? { items: [PROJECT_A], total: 1, limit: 100, offset: 0 }
        : { items: [], total: 0, limit: 100, offset: 0 },
    );
    vi.spyOn(projectService, "getProject").mockResolvedValue(PROJECT_A);
    vi.spyOn(integrationService, "listIntegrations").mockResolvedValue([INTEG_A]);
    vi.spyOn(repositoryService, "listOrganizationRepositories").mockImplementation(async (orgId) =>
      orgId === ORG_A_ID
        ? { items: [REPO_A], total: 1, limit: 12, offset: 0 }
        : { items: [], total: 0, limit: 12, offset: 0 },
    );
    vi.spyOn(repositoryService, "listProjectRepositories").mockResolvedValue({
      items: [REPO_A],
      total: 1,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(documentService, "listProjectDocuments").mockResolvedValue({
      items: [DOC_EXTRACTED, DOC_FAILED],
      total: 2,
      limit: 10,
      offset: 0,
    });
    vi.spyOn(ingestionService, "listProjectIngestionJobs").mockResolvedValue({
      items: [],
      total: 0,
      limit: 10,
      offset: 0,
    });
    vi.spyOn(ingestionService, "listRepositorySyncJobs").mockResolvedValue({
      items: [],
      total: 0,
      limit: 10,
      offset: 0,
    });
    vi.spyOn(ingestionService, "listSyncedRepositoryFiles").mockResolvedValue({
      items: [],
      total: 0,
      limit: 12,
      offset: 0,
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("supports normal sync, confirmed force sync, 409 conflict, polling until terminal, and retries", async () => {
    const queuedJob = makeJob({
      id: "j-live-1",
      status: "queued",
      total_items: 0,
      processed_items: 0,
      skipped_items: 0,
      started_at: null,
      completed_at: null,
    });
    const runningJob = makeJob({
      id: "j-live-1",
      status: "running",
      total_items: 8,
      processed_items: 4,
      skipped_items: 1,
      completed_at: null,
    });
    const partialFailedJob = makeJob({
      id: "j-live-1",
      status: "partial",
      total_items: 8,
      processed_items: 6,
      skipped_items: 1,
      failed_items: 1,
      error_code: "partial_blob_failures",
      error_message: "1 file could not be fetched from GitHub.",
    });

    let repoJobCallCount = 0;
    const listRepoJobsSpy = vi
      .spyOn(ingestionService, "listRepositorySyncJobs")
      .mockImplementation(async () => {
        repoJobCallCount += 1;
        if (repoJobCallCount === 1) {
          return { items: [queuedJob], total: 1, limit: 10, offset: 0 };
        }
        if (repoJobCallCount === 2) {
          return { items: [runningJob], total: 1, limit: 10, offset: 0 };
        }
        return { items: [partialFailedJob], total: 1, limit: 10, offset: 0 };
      });

    const triggerSyncSpy = vi
      .spyOn(ingestionService, "triggerRepositorySync")
      .mockResolvedValueOnce(queuedJob)
      .mockRejectedValueOnce(
        new ApiClientError(
          "A repository synchronization job is already queued or running.",
          409,
        ),
      )
      .mockResolvedValueOnce(makeJob({ id: "j-force-2", force_sync: true, status: "queued" }));

    const retrySpy = vi
      .spyOn(ingestionService, "retryProjectIngestionJob")
      .mockResolvedValue(makeJob({ id: "j-live-1", status: "queued", failed_items: 0 }));

    render(<TestIngestionApp />);

    expect(await screen.findByText("acme-gh/api-gateway")).toBeInTheDocument();

    // Start normal sync directly from repository row -> automatically opens panel & polls
    fireEvent.click(screen.getByRole("button", { name: "Sync Now" }));
    await waitFor(() => {
      expect(triggerSyncSpy).toHaveBeenCalledWith(ORG_A_ID, PROJ_A_ID, REPO_A_ID, {
        force: false,
      });
    });

    expect(await screen.findByLabelText("Active repository synchronization progress")).toBeInTheDocument();
    expect(screen.getByText(/Synchronization queued/i)).toBeInTheDocument();

    // Poll interval runs -> transitions running -> partial (terminal stops active banner and enables Retry)
    const historyPanel = screen.getByRole("tabpanel", { name: "Synchronization History" });
    await waitFor(
      () => {
        expect(within(historyPanel).getByText("Partial")).toBeInTheDocument();
        expect(
          within(historyPanel).getByText(/1 file could not be fetched from GitHub/i),
        ).toBeInTheDocument();
      },
      { timeout: 7000 },
    );

    const callsAfterTerminal = listRepoJobsSpy.mock.calls.length;
    expect(callsAfterTerminal).toBeGreaterThanOrEqual(3);

    // Triggering Force Sync requires confirmation modal
    fireEvent.click(screen.getByRole("button", { name: "Force Sync" }));
    const forceDialog = await screen.findByRole("dialog");
    expect(
      within(forceDialog).getByText(/issues additional GitHub API calls/i),
    ).toBeInTheDocument();
    fireEvent.click(within(forceDialog).getByRole("button", { name: "Confirm Force Sync" }));

    // Second mock rejects with 409 Conflict -> cleanly displayed in alert
    expect(
      await screen.findByText("A repository synchronization job is already queued or running."),
    ).toBeInTheDocument();

    // Confirm another Force Sync succeeds
    fireEvent.click(screen.getByRole("button", { name: "Force Sync" }));
    const forceDialog2 = await screen.findByRole("dialog");
    fireEvent.click(within(forceDialog2).getByRole("button", { name: "Confirm Force Sync" }));
    await waitFor(() => {
      expect(triggerSyncSpy).toHaveBeenLastCalledWith(ORG_A_ID, PROJ_A_ID, REPO_A_ID, {
        force: true,
      });
    });

    // Retry partial job
    fireEvent.click(within(historyPanel).getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(retrySpy).toHaveBeenCalledWith(ORG_A_ID, PROJ_A_ID, "j-live-1");
    });
  }, 15000);

  it("renders ingested source files viewer with search, pagination, empty, and error states", async () => {
    const filesSpy = vi
      .spyOn(ingestionService, "listSyncedRepositoryFiles")
      .mockImplementation(async (_org, _proj, _repo, params) => {
        if (params?.search === "nonexistent") {
          return { items: [], total: 0, limit: 12, offset: 0 };
        }
        if (params?.search === "error-case") {
          throw new ApiClientError("Failed to read file metadata index.", 500);
        }
        if ((params?.offset ?? 0) >= 12) {
          return {
            items: [
              {
                ...SYNCED_FILES[0],
                id: "f2222222-2222-2222-2222-222222222222",
                file_path: "frontend/src/App.tsx",
                language: "TypeScript",
              },
            ],
            total: 15,
            limit: 12,
            offset: 12,
          };
        }
        return {
          items: SYNCED_FILES,
          total: 15,
          limit: 12,
          offset: 0,
        };
      });

    render(<TestIngestionApp initialEntries={[`/projects/${PROJ_A_ID}?repo=${REPO_A_ID}`]} />);

    expect(await screen.findByRole("tab", { name: /Ingested Source Files/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /Ingested Source Files/i }));

    expect(await screen.findByText("backend/app/main.py")).toBeInTheDocument();
    expect(screen.getByText("Python")).toBeInTheDocument();
    expect(screen.getByText("68")).toBeInTheDocument();
    expect(screen.getByText("Showing 1–1 of 15 ingested files")).toBeInTheDocument();

    // Pagination Next
    const filesPanel = screen.getByRole("tabpanel", { name: "Ingested Source Files" });
    fireEvent.click(within(filesPanel).getByRole("button", { name: "Next" }));
    expect(await screen.findByText("frontend/src/App.tsx")).toBeInTheDocument();
    expect(screen.getByText("TypeScript")).toBeInTheDocument();

    // Search -> Empty state
    const searchInput = screen.getByLabelText(`Search ingested files in ${REPO_A.full_name}`);
    fireEvent.change(searchInput, { target: { value: "nonexistent" } });
    expect(await screen.findByText("No matching ingested source files")).toBeInTheDocument();

    // Error state + Retry
    fireEvent.change(searchInput, { target: { value: "error-case" } });
    expect(await screen.findByText(/Failed to load ingested files/i)).toBeInTheDocument();
    expect(filesSpy).toHaveBeenCalled();
  });

  it("handles document upload validation, duplicate 409, extraction polling, preview truncation, failed extraction, and pinned 409 deletion", async () => {
    const failedDocJob = makeJob({
      id: "j-doc-failed",
      repository_id: null,
      document_id: DOC_FAILED.id,
      job_type: "doc_extract",
      status: "failed",
      total_items: 1,
      processed_items: 0,
      failed_items: 1,
      error_code: "pdf_no_extractable_text",
      error_message: "PDF contains no extractable text; OCR is not enabled.",
    });

    vi.spyOn(ingestionService, "listProjectIngestionJobs").mockResolvedValue({
      items: [failedDocJob],
      total: 1,
      limit: 10,
      offset: 0,
    });

    const pendingUploadedDoc: ProjectDocument = {
      ...DOC_EXTRACTED,
      id: "d3333333-3333-3333-3333-333333333333",
      title: "Deployment Guide",
      filename: "deploy.md",
      status: "pending",
      current_version: null,
    };
    const extractedUploadedDoc: ProjectDocument = {
      ...pendingUploadedDoc,
      status: "extracted",
      current_version: {
        id: "dv333333-3333-3333-3333-333333333333",
        version_number: 1,
        content_hash: "abcdef1234567890",
        git_blob_sha: null,
        commit_sha: null,
        last_seen_commit_sha: null,
        size_bytes: 256,
        line_count: 12,
        page_count: null,
        is_pinned: false,
        created_at: "2026-12-20T12:15:00Z",
      },
    };

    let uploaded = false;
    let docPollCount = 0;
    vi.spyOn(documentService, "listProjectDocuments").mockImplementation(async () => {
      if (!uploaded) {
        return {
          items: [DOC_EXTRACTED, DOC_FAILED],
          total: 2,
          limit: 10,
          offset: 0,
        };
      }
      docPollCount += 1;
      return {
        items: [
          docPollCount <= 1 ? pendingUploadedDoc : extractedUploadedDoc,
          DOC_EXTRACTED,
          DOC_FAILED,
        ],
        total: 3,
        limit: 10,
        offset: 0,
      };
    });

    const uploadResponse: DocumentUploadResponse = {
      document: pendingUploadedDoc,
      ingestion_job: makeJob({
        id: "j-doc-up",
        repository_id: null,
        document_id: pendingUploadedDoc.id,
        job_type: "doc_extract",
        status: "queued",
        total_items: 1,
        processed_items: 0,
        skipped_items: 0,
      }),
    };

    const uploadSpy = vi
      .spyOn(documentService, "uploadProjectDocument")
      .mockRejectedValueOnce(
        new ApiClientError(
          "An identical document file has already been uploaded to this project.",
          409,
        ),
      )
      .mockImplementationOnce(async () => {
        uploaded = true;
        return uploadResponse;
      });

    const detailPreview: DocumentDetail = {
      ...DOC_EXTRACTED,
      preview: "# Redis Failover\n\nSafe markdown <script>alert(1)</script> preview body...",
      preview_truncated: true,
    };
    vi.spyOn(documentService, "getProjectDocument").mockResolvedValue(detailPreview);

    const deleteSpy = vi
      .spyOn(documentService, "deleteProjectDocument")
      .mockRejectedValueOnce(
        new ApiClientError(
          "Document has pinned historical versions referenced by investigation evidence and cannot be deleted.",
          409,
        ),
      )
      .mockResolvedValueOnce();

    render(<TestIngestionApp />);

    expect(await screen.findByText("Redis Failover Runbook")).toBeInTheDocument();
    expect(screen.getAllByText("Scanned Architecture Scan").length).toBeGreaterThanOrEqual(1);
    expect(
      screen.getAllByText(/pdf_no_extractable_text: PDF contains no extractable text/i).length,
    ).toBeGreaterThanOrEqual(1);

    // Open Upload dialog
    fireEvent.click(screen.getByRole("button", { name: "Upload Document" }));
    const uploadDialog = await screen.findByRole("dialog");

    const fileInput = within(uploadDialog).getByLabelText("Select documentation file");

    // 1. Unsupported extension
    const exeFile = new File(["binary"], "malware.exe", { type: "application/octet-stream" });
    fireEvent.change(fileInput, { target: { files: [exeFile] } });
    expect(await within(uploadDialog).findByText(/Unsupported file type/i)).toBeInTheDocument();

    // 2. Oversized file (> 10 MB)
    const bigFile = new File(["x"], "huge.md", { type: "text/markdown" });
    Object.defineProperty(bigFile, "size", { value: MAX_DOCUMENT_UPLOAD_BYTES + 1024 });
    fireEvent.change(fileInput, { target: { files: [bigFile] } });
    expect(
      await within(uploadDialog).findByText(/exceeds the 10\.0 MB maximum upload size/i),
    ).toBeInTheDocument();

    // 3. Duplicate upload -> server 409 conflict
    const validMd = new File(["# Deploy\nRunbook steps"], "deploy.md", { type: "text/markdown" });
    fireEvent.change(fileInput, { target: { files: [validMd] } });
    fireEvent.change(within(uploadDialog).getByLabelText(/Document title/i), {
      target: { value: "Deployment Guide" },
    });
    fireEvent.click(within(uploadDialog).getByRole("button", { name: "Upload Document" }));
    expect(
      await within(uploadDialog).findByText(/identical document file has already been uploaded/i),
    ).toBeInTheDocument();

    // 4. Retry upload -> succeeds (202), polls pending -> extracted
    fireEvent.click(within(uploadDialog).getByRole("button", { name: "Upload Document" }));
    await waitFor(() => {
      expect(uploadSpy).toHaveBeenCalledTimes(2);
    });
    expect(await screen.findByText("Deployment Guide")).toBeInTheDocument();
    await waitFor(
      () => {
        expect(docPollCount).toBeGreaterThanOrEqual(2);
      },
      { timeout: 6000 },
    );

    // 5. Preview truncated content safely without executing HTML
    fireEvent.click(screen.getByRole("button", { name: "Preview Redis Failover Runbook" }));
    const previewDialog = await screen.findByRole("dialog");
    expect(
      await within(previewDialog).findByText(/Preview truncated to the first/i),
    ).toBeInTheDocument();
    const pre = within(previewDialog).getByLabelText("Extracted document preview");
    expect(pre).toHaveTextContent("<script>alert(1)</script>");
    expect(previewDialog.querySelector("script")).toBeNull();
    fireEvent.click(within(previewDialog).getByRole("button", { name: "Close" }));

    // 6. Delete -> Pinned 409 Conflict -> then Delete second doc succeeds
    fireEvent.click(screen.getByRole("button", { name: "Delete Redis Failover Runbook" }));
    const deleteDialog = await screen.findByRole("dialog");
    fireEvent.click(within(deleteDialog).getByRole("button", { name: "Delete Document" }));
    expect(
      await within(deleteDialog).findByText(/pinned historical versions referenced/i),
    ).toBeInTheDocument();

    fireEvent.click(within(deleteDialog).getByRole("button", { name: "Cancel" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete Scanned Architecture Scan" }));
    const deleteDialog2 = await screen.findByRole("dialog");
    fireEvent.click(within(deleteDialog2).getByRole("button", { name: "Delete Document" }));
    await waitFor(() => {
      expect(deleteSpy).toHaveBeenLastCalledWith(ORG_A_ID, PROJ_A_ID, DOC_FAILED.id);
    });
  }, 15000);

  it("enforces viewer read-only RBAC across sync/docs/activity, displays mixed job types, and isolates org switches on Overview and Repositories", async () => {
    const completedSyncJob = makeJob({
      id: "j-org-sync-1",
      job_type: "repo_sync",
      status: "completed",
      total_items: 15,
      processed_items: 15,
      skipped_items: 0,
    });
    const failedDocJob = makeJob({
      id: "j-org-doc-2",
      repository_id: null,
      document_id: DOC_FAILED.id,
      job_type: "doc_extract",
      status: "failed",
      total_items: 1,
      processed_items: 0,
      failed_items: 1,
      error_code: "pdf_no_extractable_text",
      error_message: "PDF contains no extractable text; OCR is not enabled.",
    });

    vi.spyOn(ingestionService, "listProjectIngestionJobs").mockResolvedValue({
      items: [completedSyncJob, failedDocJob],
      total: 2,
      limit: 10,
      offset: 0,
    });

    // Overview shows real Extracted Documents + Active Jobs + Recent Activity
    const { unmount } = render(<TestIngestionApp initialEntries={["/"]} />);
    expect(await screen.findByRole("heading", { name: "Overview Dashboard" })).toBeInTheDocument();
    expect(await screen.findByText("Extracted Documents")).toBeInTheDocument();
    expect(await screen.findByText("Recent Ingestion Activity")).toBeInTheDocument();
    expect(await screen.findByText("Document Extraction")).toBeInTheDocument();

    // Switch to Beta Observer (viewer, 0 projects) -> stale Acme activity disappears
    fireEvent.click(screen.getByRole("button", { name: "Switch organization" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Beta Observer/i }));
    expect(await screen.findByText("No ingestion activity recorded yet")).toBeInTheDocument();
    expect(screen.queryByText("Document Extraction")).not.toBeInTheDocument();
    unmount();

    // Viewer organization on ProjectDetailPage -> zero write buttons visible
    useWorkspaceStore.getState().setActiveOrganizationId(ORG_B_ID);
    const betaUser: AuthenticatedUser = {
      ...USER,
      organizations: [
        {
          organization_id: ORG_B_ID,
          organization_name: "Beta Observer",
          organization_slug: "beta-observer",
          role: "viewer",
        },
      ],
    };
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(betaUser);
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue([ORGS[1]]);

    render(
      <TestIngestionApp
        initialEntries={[`/projects/${PROJ_A_ID}?repo=${REPO_A_ID}`]}
      />,
    );

    expect(await screen.findByText("Repo Sync")).toBeInTheDocument();
    expect(screen.getByText("Doc Extract")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sync Now" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Force Sync" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Upload Document" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Delete /i })).not.toBeInTheDocument();
    // Viewer CAN still preview docs & inspect ingested metadata
    expect(
      screen.getByRole("button", { name: "Preview Redis Failover Runbook" }),
    ).toBeInTheDocument();
  });

  it("supports quick Sync Now and displays suspended installation conflict error on RepositoriesPage", async () => {
    const syncSpy = vi
      .spyOn(ingestionService, "triggerRepositorySync")
      .mockRejectedValueOnce(
        new ApiClientError(
          "GitHub App installation is suspended; unsuspend it on GitHub before syncing.",
          409,
        ),
      );

    render(<TestIngestionApp initialEntries={["/repositories"]} />);

    expect(await screen.findByText("acme-gh/api-gateway")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: `Sync Now ${REPO_A.full_name}` }));

    await waitFor(() => {
      expect(syncSpy).toHaveBeenCalledWith(ORG_A_ID, PROJ_A_ID, REPO_A_ID, {
        force: false,
      });
    });

    expect(
      await screen.findByText(/GitHub App installation is suspended/i),
    ).toBeInTheDocument();
  });
});
