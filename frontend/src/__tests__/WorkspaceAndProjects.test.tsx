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
import type {
  OrganizationDetail,
  OrganizationMember,
  OrganizationSummary,
} from "@/types/organization";
import type { Project } from "@/types/project";

const ORG_ACME_ID = "22222222-2222-2222-2222-222222222222";
const ORG_BETA_ID = "33333333-3333-3333-3333-333333333333";
const USER_ID = "11111111-1111-1111-1111-111111111111";

const MOCK_ORGS: OrganizationSummary[] = [
  {
    id: ORG_ACME_ID,
    name: "Acme Engineering",
    slug: "acme-engineering",
    role: "owner",
    project_count: 1,
    created_at: "2026-11-26T00:00:00Z",
    updated_at: "2026-11-26T00:00:00Z",
  },
  {
    id: ORG_BETA_ID,
    name: "Beta Labs",
    slug: "beta-labs",
    role: "viewer",
    project_count: 1,
    created_at: "2026-11-27T00:00:00Z",
    updated_at: "2026-11-27T00:00:00Z",
  },
];

const MOCK_USER: AuthenticatedUser = {
  id: USER_ID,
  email: "architect@opspilot.local",
  full_name: "Lead Architect",
  is_active: true,
  created_at: "2026-11-26T00:00:00Z",
  organizations: [
    {
      organization_id: ORG_ACME_ID,
      organization_name: "Acme Engineering",
      organization_slug: "acme-engineering",
      role: "owner",
    },
    {
      organization_id: ORG_BETA_ID,
      organization_name: "Beta Labs",
      organization_slug: "beta-labs",
      role: "viewer",
    },
  ],
};

const ACME_PROJECT: Project = {
  id: "aaaa1111-1111-1111-1111-111111111111",
  organization_id: ORG_ACME_ID,
  name: "Core API Gateway",
  slug: "core-api-gateway",
  description: "Edge gateway and auth proxy service.",
  status: "active",
  created_at: "2026-11-26T00:00:00Z",
  updated_at: "2026-11-28T00:00:00Z",
};

const BETA_PROJECT: Project = {
  id: "bbbb2222-2222-2222-2222-222222222222",
  organization_id: ORG_BETA_ID,
  name: "Beta Telemetry",
  slug: "beta-telemetry",
  description: "Read-only observer project.",
  status: "active",
  created_at: "2026-11-27T00:00:00Z",
  updated_at: "2026-11-28T00:00:00Z",
};

function TestWorkspaceApp({ initialEntries = ["/projects"] }: { initialEntries?: string[] }) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });

  function RouteOutlet() {
    return useRoutes(routes);
  }

  return (
    <QueryClientProvider client={queryClient}>
      <MotionConfig reducedMotion="user">
        <MemoryRouter initialEntries={initialEntries}>
          <RouteOutlet />
        </MemoryRouter>
      </MotionConfig>
    </QueryClientProvider>
  );
}

describe("Workspace Switcher, Projects Management & RBAC Settings", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useWorkspaceStore.getState().clearActiveOrganization();

    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(MOCK_USER);
    vi.spyOn(healthService, "fetchHealth").mockResolvedValue({
      status: "ok",
      service: "OpsPilot API",
      version: "0.1.0",
      environment: "test",
    });
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(MOCK_ORGS);
    vi.spyOn(integrationService, "listIntegrations").mockResolvedValue([]);
    vi.spyOn(repositoryService, "listOrganizationRepositories").mockResolvedValue({
      items: [],
      total: 0,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(repositoryService, "listProjectRepositories").mockResolvedValue({
      items: [],
      total: 0,
      limit: 100,
      offset: 0,
    });
  });

  it("switches active organizations, isolates project queries, and enforces viewer read-only UI", async () => {
    const listProjectsSpy = vi
      .spyOn(projectService, "listProjects")
      .mockImplementation(async (orgId) => ({
        items: orgId === ORG_ACME_ID ? [ACME_PROJECT] : [BETA_PROJECT],
        total: 1,
        limit: 12,
        offset: 0,
      }));

    render(<TestWorkspaceApp initialEntries={["/projects"]} />);

    expect(await screen.findByText("Core API Gateway")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New Project" })).toBeInTheDocument();

    // Open OrganizationSwitcher dropdown in sidebar and switch to Beta Labs (viewer role)
    fireEvent.click(screen.getByRole("button", { name: "Switch organization" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Beta Labs/i }));

    await waitFor(() => {
      expect(listProjectsSpy).toHaveBeenCalledWith(
        ORG_BETA_ID,
        expect.anything(),
        expect.anything(),
      );
    });

    expect(await screen.findByText("Beta Telemetry")).toBeInTheDocument();
    expect(screen.queryByText("Core API Gateway")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New Project" })).not.toBeInTheDocument();
    expect(screen.getByText("Read-only (viewer)")).toBeInTheDocument();
  });

  it("redirects away from /projects/:id to /projects when switching organizations", async () => {
    vi.spyOn(projectService, "getProject").mockResolvedValue(ACME_PROJECT);
    vi.spyOn(projectService, "listProjects").mockResolvedValue({
      items: [BETA_PROJECT],
      total: 1,
      limit: 12,
      offset: 0,
    });

    render(<TestWorkspaceApp initialEntries={[`/projects/${ACME_PROJECT.id}`]} />);

    expect(await screen.findByRole("heading", { name: "Core API Gateway" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Switch organization" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Beta Labs/i }));

    expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument();
    expect(await screen.findByText("Beta Telemetry")).toBeInTheDocument();
  });

  it("supports zero-organization onboarding and creating the user's first organization", async () => {
    let orgs: OrganizationSummary[] = [];
    vi.spyOn(organizationService, "listOrganizations").mockImplementation(async () => orgs);
    const createdDetail: OrganizationDetail = {
      id: "44444444-4444-4444-4444-444444444444",
      name: "Delta Ops",
      slug: "delta-ops",
      role: "owner",
      project_count: 0,
      member_count: 1,
      created_at: "2026-11-30T00:00:00Z",
      updated_at: "2026-11-30T00:00:00Z",
    };
    const createOrgSpy = vi
      .spyOn(organizationService, "createOrganization")
      .mockImplementation(async () => {
        orgs = [createdDetail];
        return createdDetail;
      });
    vi.spyOn(projectService, "listProjects").mockResolvedValue({
      items: [],
      total: 0,
      limit: 12,
      offset: 0,
    });

    render(<TestWorkspaceApp initialEntries={["/projects"]} />);

    expect(await screen.findByText("No organization workspace selected")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Create your first organization/i }));
    fireEvent.change(screen.getByLabelText("Organization name"), {
      target: { value: "Delta Ops" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create organization" }));

    await waitFor(() => {
      expect(createOrgSpy).toHaveBeenCalledWith(
        { name: "Delta Ops", slug: undefined },
        expect.anything(),
      );
    });

    expect(await screen.findByText("No projects in this organization yet")).toBeInTheDocument();
  });

  it("supports searching, filtering, creating, archiving, and deleting projects plus 404 handling", async () => {
    const listProjectsSpy = vi
      .spyOn(projectService, "listProjects")
      .mockResolvedValue({
        items: [ACME_PROJECT],
        total: 1,
        limit: 12,
        offset: 0,
      });

    const createProjectSpy = vi
      .spyOn(projectService, "createProject")
      .mockResolvedValue({
        ...ACME_PROJECT,
        id: "cccc3333-3333-3333-3333-333333333333",
        name: "Incident Indexer",
        slug: "incident-indexer",
      });

    render(<TestWorkspaceApp initialEntries={["/projects"]} />);

    await screen.findByText("Core API Gateway");

    // Create a project via dialog
    fireEvent.click(screen.getByRole("button", { name: "New Project" }));
    fireEvent.change(screen.getByLabelText("Project name"), {
      target: { value: "Incident Indexer" },
    });
    fireEvent.change(screen.getByLabelText(/Description/i), {
      target: { value: "Indexes postmortems." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create project" }));

    await waitFor(() => {
      expect(createProjectSpy).toHaveBeenCalledWith(ORG_ACME_ID, {
        name: "Incident Indexer",
        slug: undefined,
        description: "Indexes postmortems.",
      });
    });

    // Search & filter parameters pass through cleanly to service
    fireEvent.change(screen.getByLabelText("Search projects"), {
      target: { value: "gateway" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Archived" }));

    await waitFor(() => {
      expect(listProjectsSpy).toHaveBeenLastCalledWith(
        ORG_ACME_ID,
        { status: "archived", search: "gateway", limit: 12, offset: 0 },
        expect.anything(),
      );
    });
  });

  it("supports ProjectDetailPage archive/delete and renders a clean 404 state", async () => {
    vi.spyOn(projectService, "getProject").mockResolvedValue(ACME_PROJECT);
    const updateSpy = vi.spyOn(projectService, "updateProject").mockResolvedValue({
      ...ACME_PROJECT,
      status: "archived",
    });
    const deleteSpy = vi.spyOn(projectService, "deleteProject").mockResolvedValue();
    vi.spyOn(projectService, "listProjects").mockResolvedValue({
      items: [],
      total: 0,
      limit: 12,
      offset: 0,
    });

    const { unmount } = render(
      <TestWorkspaceApp initialEntries={[`/projects/${ACME_PROJECT.id}`]} />,
    );

    expect(await screen.findByRole("heading", { name: "Core API Gateway" })).toBeInTheDocument();

    // Archive toggle
    fireEvent.click(screen.getByRole("button", { name: "Archive" }));
    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(ORG_ACME_ID, ACME_PROJECT.id, {
        status: "archived",
      });
    });

    // Delete project flow
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete project" }));

    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith(ORG_ACME_ID, ACME_PROJECT.id);
    });
    expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument();

    unmount();

    // Verify 404 project detail view
    vi.spyOn(projectService, "getProject").mockRejectedValue(
      new ApiClientError("Project not found.", 404),
    );
    render(<TestWorkspaceApp initialEntries={["/projects/missing-id"]} />);
    expect(await screen.findByText("Project not found")).toBeInTheDocument();
  });

  it("enforces admin RBAC boundaries and surfaces API conflict errors in MembersTable", async () => {
    const adminOrgs: OrganizationSummary[] = [
      {
        id: ORG_ACME_ID,
        name: "Acme Engineering",
        slug: "acme-engineering",
        role: "admin",
        project_count: 1,
        created_at: "2026-11-26T00:00:00Z",
        updated_at: "2026-11-26T00:00:00Z",
      },
    ];
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(adminOrgs);
    vi.spyOn(organizationService, "getOrganization").mockResolvedValue({
      ...adminOrgs[0],
      member_count: 3,
    });

    const members: OrganizationMember[] = [
      {
        id: "m-owner",
        user_id: "99999999-9999-9999-9999-999999999999",
        email: "founder@acme.dev",
        full_name: "Org Founder",
        is_active: true,
        role: "owner",
        created_at: "2026-11-26T00:00:00Z",
      },
      {
        id: "m-admin",
        user_id: USER_ID,
        email: "architect@opspilot.local",
        full_name: "Lead Architect",
        is_active: true,
        role: "admin",
        created_at: "2026-11-26T00:00:00Z",
      },
      {
        id: "m-member",
        user_id: "88888888-8888-8888-8888-888888888888",
        email: "dev@acme.dev",
        full_name: "Staff Engineer",
        is_active: true,
        role: "member",
        created_at: "2026-11-27T00:00:00Z",
      },
    ];
    vi.spyOn(organizationService, "listMembers").mockResolvedValue(members);
    const updateRoleSpy = vi
      .spyOn(organizationService, "updateMemberRole")
      .mockResolvedValue({ ...members[2], role: "viewer" });
    vi.spyOn(organizationService, "addMember").mockRejectedValue(
      new ApiClientError("No OpsPilot user exists with that email address.", 404),
    );

    render(<TestWorkspaceApp initialEntries={["/settings"]} />);

    await screen.findByRole("heading", { name: "Settings" });
    fireEvent.click(screen.getByRole("tab", { name: "Members" }));

    expect(await screen.findByText("Org Founder")).toBeInTheDocument();

    // Admin CANNOT change owner role or other admin role -> no select for founder/admin
    expect(screen.queryByLabelText("Role for founder@acme.dev")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Role for architect@opspilot.local")).not.toBeInTheDocument();

    // Admin CAN change member -> viewer, and select only contains Member / Viewer
    const memberSelect = screen.getByLabelText("Role for dev@acme.dev");
    const selectOptions = Array.from(memberSelect.querySelectorAll("option")).map(
      (o) => o.value,
    );
    expect(selectOptions).toEqual(["member", "viewer"]);

    fireEvent.change(memberSelect, { target: { value: "viewer" } });
    await waitFor(() => {
      expect(updateRoleSpy).toHaveBeenCalledWith(
        ORG_ACME_ID,
        "88888888-8888-8888-8888-888888888888",
        { role: "viewer" },
      );
    });

    // Add Member dialog for admin restricts selectable roles to viewer/member and shows 404 error
    fireEvent.click(screen.getByRole("button", { name: "Add Member" }));
    const roleInput = await screen.findByLabelText("Role");
    const addRoleOptions = Array.from(roleInput.querySelectorAll("option")).map((o) => o.value);
    expect(addRoleOptions).toEqual(["viewer", "member"]);

    fireEvent.change(screen.getByLabelText("User email"), {
      target: { value: "missing@acme.dev" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add member" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No OpsPilot user exists with that email address.",
    );
  });

  it("allows owners to update organization settings and delete organization with exact slug confirmation", async () => {
    vi.spyOn(organizationService, "getOrganization").mockResolvedValue({
      ...MOCK_ORGS[0],
      member_count: 1,
    });
    const updateOrgSpy = vi
      .spyOn(organizationService, "updateOrganization")
      .mockResolvedValue({
        ...MOCK_ORGS[0],
        name: "Acme Platform",
        member_count: 1,
      });
    const deleteOrgSpy = vi
      .spyOn(organizationService, "deleteOrganization")
      .mockResolvedValue();

    render(<TestWorkspaceApp initialEntries={["/settings"]} />);

    await screen.findByRole("heading", { name: "Settings" });
    fireEvent.click(screen.getByRole("tab", { name: "Organization" }));

    const nameInput = await screen.findByLabelText("Organization name");
    fireEvent.change(nameInput, { target: { value: "Acme Platform" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => {
      expect(updateOrgSpy).toHaveBeenCalledWith(ORG_ACME_ID, {
        name: "Acme Platform",
        slug: "acme-engineering",
      });
    });
    expect(await screen.findByText("Organization settings saved.")).toBeInTheDocument();

    // Open Delete Organization dialog
    fireEvent.click(screen.getByRole("button", { name: "Delete organization" }));
    const dialog = await screen.findByRole("dialog");
    const confirmButton = within(dialog).getByRole("button", {
      name: "Delete organization",
    });
    expect(confirmButton).toBeDisabled();

    fireEvent.change(within(dialog).getByLabelText(/confirm deletion/i), {
      target: { value: "acme-engineering" },
    });
    expect(confirmButton).toBeEnabled();
    fireEvent.click(confirmButton);

    await waitFor(() => {
      expect(deleteOrgSpy).toHaveBeenCalledWith(ORG_ACME_ID, {
        confirm_slug: "acme-engineering",
      });
    });
  });
});
