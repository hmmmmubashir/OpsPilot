import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MotionConfig } from "framer-motion";
import { MemoryRouter, useRoutes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { routes } from "@/router";
import * as authService from "@/services/authService";
import * as healthService from "@/services/healthService";
import * as integrationService from "@/services/integrationService";
import * as organizationService from "@/services/organizationService";
import * as projectService from "@/services/projectService";
import * as repositoryService from "@/services/repositoryService";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import { ApiClientError } from "@/types/api";
import type { AuthenticatedUser } from "@/types/auth";
import type { Integration } from "@/types/integration";
import type { OrganizationSummary } from "@/types/organization";
import type { Project } from "@/types/project";
import type { GitHubDiscoveredRepository, Repository } from "@/types/repository";

const ORG_A_ID = "11111111-1111-1111-1111-111111111111";
const ORG_B_ID = "22222222-2222-2222-2222-222222222222";
const PROJ_A_ID = "aaaa1111-1111-1111-1111-111111111111";
const INTEG_A1_ID = "bbbb1111-1111-1111-1111-111111111111";
const INTEG_A2_ID = "bbbb2222-2222-2222-2222-222222222222";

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

const INTEG_A1: Integration = {
  id: INTEG_A1_ID,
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

const INTEG_A2: Integration = {
  id: INTEG_A2_ID,
  organization_id: ORG_A_ID,
  provider: "github",
  installation_id: 50002,
  external_account_id: 702,
  external_account_login: "octo-personal",
  external_account_type: "User",
  repository_selection: "all",
  permissions: { contents: "read", metadata: "read" },
  status: "suspended",
  last_validated_at: "2026-12-19T12:00:00Z",
  repository_count: 0,
  created_at: "2026-12-19T00:00:00Z",
  updated_at: "2026-12-19T12:00:00Z",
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

const LINKED_REPO: Repository = {
  id: "cccc1111-1111-1111-1111-111111111111",
  organization_id: ORG_A_ID,
  project_id: PROJ_A_ID,
  integration_id: INTEG_A1_ID,
  connected_by_user_id: USER.id,
  github_repo_id: 101,
  owner_name: "acme-gh",
  repo_name: "api-gateway",
  full_name: "acme-gh/api-gateway",
  default_branch: "main",
  is_private: true,
  html_url: "https://github.com/acme-gh/api-gateway",
  description: "Edge gateway proxy",
  index_status: "pending",
  last_synced_at: null,
  created_at: "2026-12-20T11:00:00Z",
  updated_at: "2026-12-20T11:00:00Z",
};

const DISCOVERED_REPOS: GitHubDiscoveredRepository[] = [
  {
    github_repo_id: 101,
    owner_name: "acme-gh",
    repo_name: "api-gateway",
    full_name: "acme-gh/api-gateway",
    default_branch: "main",
    is_private: true,
    description: "Edge gateway proxy",
    html_url: "https://github.com/acme-gh/api-gateway",
  },
  {
    github_repo_id: 102,
    owner_name: "acme-gh",
    repo_name: "worker-engine",
    full_name: "acme-gh/worker-engine",
    default_branch: "main",
    is_private: true,
    description: "Async indexing queue",
    html_url: "https://github.com/acme-gh/worker-engine",
  },
];

function TestGitHubApp({ initialEntries = ["/integrations"] }: { initialEntries?: string[] }) {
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

describe("GitHub Integrations & Repository Explorer", () => {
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
    vi.spyOn(projectService, "listProjects").mockResolvedValue({
      items: [PROJECT_A],
      total: 1,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(projectService, "getProject").mockResolvedValue(PROJECT_A);
  });

  it("handles empty integrations, Connect GitHub redirect, and OAuth callback banners", async () => {
    vi.spyOn(integrationService, "listIntegrations").mockResolvedValue([]);
    const authorizeSpy = vi
      .spyOn(integrationService, "authorizeGitHub")
      .mockResolvedValue({
        authorize_url: "https://github.com/apps/opspilot/installations/new?state=abc",
      });

    const assignMock = vi.fn();
    Object.defineProperty(window, "location", {
      writable: true,
      value: { ...window.location, assign: assignMock },
    });

    const { unmount } = render(<TestGitHubApp initialEntries={["/integrations"]} />);

    expect(await screen.findByText("No GitHub installations connected yet")).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole("button", { name: "Connect GitHub" })[0]);
    await waitFor(() => {
      expect(authorizeSpy).toHaveBeenCalledWith(ORG_A_ID);
      expect(assignMock).toHaveBeenCalledWith(
        "https://github.com/apps/opspilot/installations/new?state=abc",
      );
    });
    unmount();

    // Pending approval callback notification
    const { unmount: u2 } = render(
      <TestGitHubApp initialEntries={["/integrations?github=pending_approval"]} />,
    );
    expect(
      await screen.findByText(/administrator approval is pending/i),
    ).toBeInTheDocument();
    u2();

    // OAuth error callback hides raw details and shows friendly guidance
    const { unmount: u3 } = render(
      <TestGitHubApp
        initialEntries={["/integrations?github=error&reason=InvalidOAuthStateError"]}
      />,
    );
    expect(
      await screen.findByText(/authorization state expired or was already used/i),
    ).toBeInTheDocument();
    u3();

    // OAuth success callback triggers connected message & re-fetches
    const listSpy = vi
      .spyOn(integrationService, "listIntegrations")
      .mockResolvedValue([INTEG_A1]);
    render(<TestGitHubApp initialEntries={["/integrations?github=connected"]} />);
    expect(
      await screen.findByText("GitHub App installation connected and verified."),
    ).toBeInTheDocument();
    expect(await screen.findByText("@acme-gh")).toBeInTheDocument();
    expect(listSpy).toHaveBeenCalled();
  });

  it("renders multiple installations, refreshes status, disconnects, and enforces viewer/org isolation", async () => {
    vi.spyOn(integrationService, "listIntegrations").mockImplementation(async (orgId) =>
      orgId === ORG_A_ID ? [INTEG_A1, INTEG_A2] : [],
    );
    const refreshSpy = vi
      .spyOn(integrationService, "refreshIntegration")
      .mockResolvedValue({ ...INTEG_A1, repository_count: 2 });
    const disconnectSpy = vi
      .spyOn(integrationService, "disconnectIntegration")
      .mockResolvedValue();

    render(<TestGitHubApp initialEntries={["/integrations"]} />);

    expect(await screen.findByText("@acme-gh")).toBeInTheDocument();
    expect(screen.getByText("@octo-personal")).toBeInTheDocument();
    expect(screen.getByText("Suspended")).toBeInTheDocument();
    expect(screen.getAllByText("contents: read")).toHaveLength(2);

    // Refresh first installation
    const refreshButtons = screen.getAllByRole("button", { name: "Refresh" });
    fireEvent.click(refreshButtons[0]);
    await waitFor(() => {
      expect(refreshSpy).toHaveBeenCalledWith(ORG_A_ID, INTEG_A1_ID);
    });

    // Disconnect confirmation dialog preserves metadata wording
    const disconnectButtons = screen.getAllByRole("button", { name: "Disconnect" });
    fireEvent.click(disconnectButtons[0]);
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/Existing linked project repository metadata is retained/i)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Disconnect integration" }));
    await waitFor(() => {
      expect(disconnectSpy).toHaveBeenCalledWith(ORG_A_ID, INTEG_A1_ID);
    });

    // Switch organization to Beta Observer (viewer role, 0 installations)
    fireEvent.click(screen.getByRole("button", { name: "Switch organization" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Beta Observer/i }));

    expect(await screen.findByText("No GitHub installations connected yet")).toBeInTheDocument();
    expect(screen.queryByText("@acme-gh")).not.toBeInTheDocument();
    expect(
      screen.getByText(/permissions are required to connect, refresh, or disconnect/i),
    ).toBeInTheDocument();
    expect(screen.getByText("Read-only (viewer)")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Connect GitHub/i })).not.toBeInTheDocument();
  });

  it("supports ConnectRepositoryDialog search, pagination, installation switch, duplicate errors, and unlinking", async () => {
    vi.spyOn(integrationService, "listIntegrations").mockResolvedValue([INTEG_A1, INTEG_A2]);
    vi.spyOn(repositoryService, "listOrganizationRepositories").mockResolvedValue({
      items: [LINKED_REPO],
      total: 1,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(repositoryService, "listProjectRepositories").mockResolvedValue({
      items: [LINKED_REPO],
      total: 1,
      limit: 100,
      offset: 0,
    });

    const discoverSpy = vi
      .spyOn(repositoryService, "discoverInstallationRepositories")
      .mockImplementation(async (_orgId, integrationId, params) => {
        if (integrationId === INTEG_A2_ID) {
          throw new ApiClientError(
            "Suspended",
            409,
            undefined,
            "github_installation_suspended",
          );
        }
        return {
          integration_id: integrationId,
          items: params?.search ? [DISCOVERED_REPOS[1]] : DISCOVERED_REPOS,
          total: params?.search ? 1 : 12,
          page: params?.page ?? 1,
          per_page: 10,
        };
      });

    const connectSpy = vi
      .spyOn(repositoryService, "connectRepositoryToProject")
      .mockResolvedValue({
        ...LINKED_REPO,
        id: "dddd2222-2222-2222-2222-222222222222",
        github_repo_id: 102,
        repo_name: "worker-engine",
        full_name: "acme-gh/worker-engine",
      });

    const removeSpy = vi
      .spyOn(repositoryService, "removeRepositoryFromProject")
      .mockResolvedValue();

    render(<TestGitHubApp initialEntries={[`/projects/${PROJ_A_ID}`]} />);

    expect(await screen.findByText("acme-gh/api-gateway")).toBeInTheDocument();
    expect(screen.getByText("Pending Indexing")).toBeInTheDocument();

    // Open Connect Repository dialog from ProjectDetailPage
    fireEvent.click(screen.getByRole("button", { name: "Connect Repository" }));
    const dialog = await screen.findByRole("dialog");

    expect(await within(dialog).findByText("acme-gh/worker-engine")).toBeInTheDocument();
    expect(within(dialog).getByText("Already connected")).toBeInTheDocument();
    expect(within(dialog).getByText("Page 1 of 2 (12 repositories)")).toBeInTheDocument();

    // Switch installation to INTEG_A2 -> shows suspended installation error cleanly
    fireEvent.change(within(dialog).getByLabelText("GitHub installation"), {
      target: { value: INTEG_A2_ID },
    });
    expect(
      await within(dialog).findByText(/installation is suspended on GitHub/i),
    ).toBeInTheDocument();

    // Switch back to INTEG_A1, test search + next page, select worker-engine and connect
    fireEvent.change(within(dialog).getByLabelText("GitHub installation"), {
      target: { value: INTEG_A1_ID },
    });
    await within(dialog).findByText("acme-gh/worker-engine");

    fireEvent.click(within(dialog).getByRole("button", { name: "Next" }));
    await waitFor(() => {
      expect(discoverSpy).toHaveBeenCalledWith(
        ORG_A_ID,
        INTEG_A1_ID,
        expect.objectContaining({ page: 2, per_page: 10 }),
        expect.anything(),
      );
    });

    fireEvent.change(within(dialog).getByLabelText("Search GitHub repositories"), {
      target: { value: "worker" },
    });
    await waitFor(() => {
      expect(discoverSpy).toHaveBeenCalledWith(
        ORG_A_ID,
        INTEG_A1_ID,
        expect.objectContaining({ search: "worker", page: 1 }),
        expect.anything(),
      );
    });

    fireEvent.click(within(dialog).getByRole("button", { name: /acme-gh\/worker-engine/i }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Connect Repository" }));

    await waitFor(() => {
      expect(connectSpy).toHaveBeenCalledWith(ORG_A_ID, PROJ_A_ID, {
        integration_id: INTEG_A1_ID,
        github_repo_id: 102,
      });
    });

    // Unlink existing repository via RemoveRepositoryDialog
    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    const unlinkDialog = await screen.findByRole("dialog");
    expect(
      within(unlinkDialog).getByText(/ADR-0007 repository retention policy/i),
    ).toBeInTheDocument();
    fireEvent.click(within(unlinkDialog).getByRole("button", { name: "Disconnect repository" }));

    await waitFor(() => {
      expect(removeSpy).toHaveBeenCalledWith(ORG_A_ID, PROJ_A_ID, LINKED_REPO.id);
    });
  });

  it("renders organization RepositoriesPage filters, isolates cross-org queries, and updates Overview count", async () => {
    vi.spyOn(integrationService, "listIntegrations").mockResolvedValue([INTEG_A1]);
    vi.spyOn(repositoryService, "listOrganizationRepositories").mockImplementation(async (orgId) =>
      orgId === ORG_A_ID
        ? { items: [LINKED_REPO], total: 1, limit: 12, offset: 0 }
        : { items: [], total: 0, limit: 12, offset: 0 },
    );

    const { unmount } = render(<TestGitHubApp initialEntries={["/"]} />);
    expect(await screen.findByRole("heading", { name: "Overview Dashboard" })).toBeInTheDocument();
    expect(await screen.findByText("acme-gh/api-gateway")).toBeInTheDocument();
    unmount();

    render(<TestGitHubApp initialEntries={["/repositories"]} />);
    expect(await screen.findByText("acme-gh/api-gateway")).toBeInTheDocument();
    expect(screen.getByText("Core Platform")).toBeInTheDocument();
    expect(screen.getByText("@acme-gh")).toBeInTheDocument();

    // Switch to Beta Observer (viewer, 0 repos) -> stale Acme repo disappears and read-only enforced
    fireEvent.click(screen.getByRole("button", { name: "Switch organization" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Beta Observer/i }));

    expect(await screen.findByText("No repositories connected yet")).toBeInTheDocument();
    expect(screen.queryByText("acme-gh/api-gateway")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Connect Repository" })).not.toBeInTheDocument();
  });
});
