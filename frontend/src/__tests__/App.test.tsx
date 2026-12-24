import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MotionConfig } from "framer-motion";
import { MemoryRouter, useRoutes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { routes } from "@/router";
import * as approvalService from "@/services/approvalService";
import * as authService from "@/services/authService";
import * as healthService from "@/services/healthService";
import * as integrationService from "@/services/integrationService";
import * as organizationService from "@/services/organizationService";
import * as projectService from "@/services/projectService";
import * as repositoryService from "@/services/repositoryService";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import type { AuthenticatedUser } from "@/types/auth";
import type { OrganizationSummary } from "@/types/organization";

const MOCK_ORGS: OrganizationSummary[] = [
  {
    id: "22222222-2222-2222-2222-222222222222",
    name: "Acme Engineering",
    slug: "acme-engineering",
    role: "owner",
    project_count: 0,
    created_at: "2026-11-26T00:00:00Z",
    updated_at: "2026-11-26T00:00:00Z",
  },
];

const MOCK_USER: AuthenticatedUser = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "architect@opspilot.local",
  full_name: "Lead Architect",
  is_active: true,
  created_at: "2026-11-26T00:00:00Z",
  organizations: [
    {
      organization_id: "22222222-2222-2222-2222-222222222222",
      organization_name: "Acme Engineering",
      organization_slug: "acme-engineering",
      role: "owner",
    },
  ],
};

function TestApp({ initialEntries = ["/"] }: { initialEntries?: string[] }) {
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

describe("OpsPilot Application Shell & Protected Routing", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useWorkspaceStore.getState().clearActiveOrganization();
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(MOCK_ORGS);
    vi.spyOn(integrationService, "listIntegrations").mockResolvedValue([]);
    vi.spyOn(projectService, "listProjects").mockResolvedValue({
      items: [],
      total: 0,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(repositoryService, "listOrganizationRepositories").mockResolvedValue({
      items: [],
      total: 0,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(approvalService, "listOrganizationProposals").mockResolvedValue({
      items: [],
      total: 0,
      limit: 12,
      offset: 0,
    });
  });

  it("redirects unauthenticated users to /login", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(null);

    render(<TestApp initialEntries={["/repositories"]} />);

    expect(
      await screen.findByRole("heading", { name: "Sign in to OpsPilot" }),
    ).toBeInTheDocument();
  });

  it("renders the Overview Dashboard with authenticated user and live health status", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(MOCK_USER);
    vi.spyOn(healthService, "fetchHealth").mockResolvedValue({
      status: "ok",
      service: "OpsPilot API",
      version: "0.1.0",
      environment: "test",
    });

    render(<TestApp />);

    expect(
      await screen.findByRole("heading", { name: "Overview Dashboard" }),
    ).toBeInTheDocument();
    expect((await screen.findAllByText("Acme Engineering")).length).toBeGreaterThan(0);
    expect(screen.getByText("Lead Architect")).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByText("OpsPilot API")).toBeInTheDocument();
      expect(screen.getByText("Operational")).toBeInTheDocument();
    });
  });

  it("shows an explicit error state when the backend health check fails", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(MOCK_USER);
    vi.spyOn(healthService, "fetchHealth").mockRejectedValue(new Error("Network error"));

    render(<TestApp />);

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(
        "Backend unreachable: Network error",
      );
    });
  });

  it("navigates across all protected structural sections without fabricated data", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(MOCK_USER);
    vi.spyOn(healthService, "fetchHealth").mockResolvedValue({
      status: "ok",
      service: "OpsPilot API",
      version: "0.1.0",
      environment: "test",
    });

    render(<TestApp />);

    await screen.findByRole("heading", { name: "Overview Dashboard" });

    const targets: Array<{ nav: string; heading: string; expectedText: string }> = [
      {
        nav: "Projects",
        heading: "Projects",
        expectedText: "No projects in this organization yet",
      },
      {
        nav: "Repositories",
        heading: "Repositories",
        expectedText: "No repositories connected yet",
      },
      {
        nav: "Investigations",
        heading: "Investigations",
        expectedText: "No active investigations",
      },
      {
        nav: "History",
        heading: "Investigation History",
        expectedText: "No archived investigations yet",
      },
      {
        nav: "Approvals",
        heading: "Approvals",
        expectedText: "No pending approval requests",
      },
      {
        nav: "Integrations",
        heading: "Integrations",
        expectedText: "Not Connected",
      },
      {
        nav: "Settings",
        heading: "Settings",
        expectedText: "Authenticated Profile & Organizations",
      },
    ];

    for (const target of targets) {
      fireEvent.click(screen.getByRole("link", { name: target.nav }));
      expect(await screen.findByRole("heading", { name: target.heading })).toBeInTheDocument();
      expect(await screen.findByText(target.expectedText)).toBeInTheDocument();
    }

    fireEvent.click(screen.getByRole("tab", { name: "Appearance & Runtime" }));
    expect(await screen.findByText("VITE_API_BASE_URL")).toBeInTheDocument();
  });

  it("renders a 404 Not Found page for unknown routes when authenticated", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(MOCK_USER);
    vi.spyOn(healthService, "fetchHealth").mockResolvedValue({
      status: "ok",
      service: "OpsPilot API",
      version: "0.1.0",
      environment: "test",
    });

    render(<TestApp initialEntries={["/non-existent-route"]} />);

    expect(await screen.findByText("Page not found")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Return to Overview" })).toHaveAttribute("href", "/");
  });
});
