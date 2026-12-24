import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MotionConfig } from "framer-motion";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ProtectedRoute } from "@/components/auth/ProtectedRoute";
import { AppShell } from "@/components/layout/AppShell";
import { ProjectDetailPage } from "@/pages/ProjectDetailPage";
import * as authService from "@/services/authService";
import * as documentService from "@/services/documentService";
import * as ingestionService from "@/services/ingestionService";
import * as investigationService from "@/services/investigationService";
import * as mcpTokenService from "@/services/mcpTokenService";
import * as organizationService from "@/services/organizationService";
import * as projectService from "@/services/projectService";
import * as repositoryService from "@/services/repositoryService";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import type { AuthenticatedUser } from "@/types/auth";
import type { MCPTokenCreatedResponse, MCPTokenMetadata } from "@/types/mcpToken";
import type { OrganizationSummary } from "@/types/organization";
import type { Project } from "@/types/project";

const ORG_ID = "11111111-1111-1111-1111-111111111111";
const PROJ_ID = "33333333-3333-3333-3333-333333333333";

const USER: AuthenticatedUser = {
  id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
  email: "dev@opspilot.dev",
  full_name: "OpsPilot Dev",
  is_active: true,
  created_at: "2026-12-01T00:00:00Z",
  organizations: [
    {
      organization_id: ORG_ID,
      organization_name: "Acme Engineering",
      organization_slug: "acme-engineering",
      role: "member",
    },
  ],
};

const ORGS: OrganizationSummary[] = [
  {
    id: ORG_ID,
    name: "Acme Engineering",
    slug: "acme-engineering",
    role: "member",
    project_count: 1,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  },
];

const PROJECT: Project = {
  id: PROJ_ID,
  organization_id: ORG_ID,
  name: "Core Platform",
  slug: "core-platform",
  description: "Backend microservices",
  status: "active",
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
};

function TestMcpApp() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  });

  return (
    <QueryClientProvider client={queryClient}>
      <MotionConfig reducedMotion="user">
        <MemoryRouter initialEntries={[`/projects/${PROJ_ID}`]}>
          <Routes>
            <Route element={<ProtectedRoute />}>
              <Route element={<AppShell />}>
                <Route path="/projects/:projectId" element={<ProjectDetailPage />} />
              </Route>
            </Route>
          </Routes>
        </MemoryRouter>
      </MotionConfig>
    </QueryClientProvider>
  );
}

describe("Task 09 Milestone 3 Project MCP Access Management", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useWorkspaceStore.getState().clearActiveOrganization();
    useWorkspaceStore.getState().setActiveOrganizationId(ORG_ID);

    vi.spyOn(authService, "fetchCsrfToken").mockResolvedValue({ csrf_token: "test-csrf" });
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(USER);
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue(ORGS);
    vi.spyOn(projectService, "getProject").mockResolvedValue(PROJECT);
    vi.spyOn(repositoryService, "listProjectRepositories").mockResolvedValue({
      items: [],
      total: 0,
      limit: 100,
      offset: 0,
    });
    vi.spyOn(documentService, "listProjectDocuments").mockResolvedValue({
      items: [],
      total: 0,
      limit: 20,
      offset: 0,
    });
    vi.spyOn(ingestionService, "listProjectIngestionJobs").mockResolvedValue({
      items: [],
      total: 0,
      limit: 20,
      offset: 0,
    });
    vi.spyOn(investigationService, "listInvestigations").mockResolvedValue({
      items: [],
      total: 0,
      limit: 5,
      offset: 0,
    });
  });

  it("supports creating, displaying once, copying, listing metadata, and revoking an MCP token", async () => {
    const existingMeta: MCPTokenMetadata = {
      id: "99999999-1111-1111-1111-111111111111",
      user_id: USER.id,
      organization_id: ORG_ID,
      project_id: PROJ_ID,
      name: "Cursor Local",
      token_prefix: "opmcp_abcd1234",
      scopes: ["knowledge:read", "oske:read", "investigations:read"],
      created_at: "2026-12-24T10:00:00Z",
      expires_at: "2027-01-23T10:00:00Z",
      revoked_at: null,
      last_used_at: "2026-12-24T11:00:00Z",
      is_active: true,
    };

    const createdResp: MCPTokenCreatedResponse = {
      id: "99999999-2222-2222-2222-222222222222",
      user_id: USER.id,
      organization_id: ORG_ID,
      project_id: PROJ_ID,
      name: "Claude Desktop",
      token_prefix: "opmcp_wxyz5678",
      scopes: ["knowledge:read", "oske:read", "investigations:read"],
      created_at: "2026-12-24T12:00:00Z",
      expires_at: "2027-03-24T12:00:00Z",
      revoked_at: null,
      last_used_at: null,
      is_active: true,
      token: "opmcp_wxyz5678_full_one_time_secret_value",
    };

    let tokenRows: MCPTokenMetadata[] = [existingMeta];
    const listSpy = vi
      .spyOn(mcpTokenService, "listProjectMcpTokens")
      .mockImplementation(async () => ({ items: tokenRows, total: tokenRows.length }));
    const createSpy = vi
      .spyOn(mcpTokenService, "createProjectMcpToken")
      .mockImplementation(async () => {
        const { token: _secret, ...metaOnly } = createdResp;
        tokenRows = [metaOnly, ...tokenRows];
        return createdResp;
      });
    const revokeSpy = vi
      .spyOn(mcpTokenService, "revokeProjectMcpToken")
      .mockImplementation(async (_o, _p, tokenId) => {
        tokenRows = tokenRows.map((row) =>
          row.id === tokenId
            ? { ...row, revoked_at: "2026-12-24T12:05:00Z", is_active: false }
            : row,
        );
        return tokenRows.find((r) => r.id === tokenId)!;
      });

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });

    render(<TestMcpApp />);

    expect(await screen.findByText("MCP Access (Read-Only STDIO)")).toBeInTheDocument();
    expect(await screen.findByText("Cursor Local")).toBeInTheDocument();
    expect(screen.getByText("opmcp_abcd1234...")).toBeInTheDocument();
    expect(listSpy).toHaveBeenCalled();

    // Validation rejects blank/short label
    fireEvent.change(screen.getByLabelText("Credential label"), { target: { value: "a" } });
    fireEvent.click(screen.getByRole("button", { name: "Create MCP Token" }));
    expect(await screen.findByText(/at least 2 characters/i)).toBeInTheDocument();
    expect(createSpy).not.toHaveBeenCalled();

    // Valid creation with 90 days expiry reveals secret once
    fireEvent.change(screen.getByLabelText("Credential label"), {
      target: { value: "Claude Desktop" },
    });
    fireEvent.change(screen.getByLabelText("Token expiration"), { target: { value: "90" } });
    fireEvent.click(screen.getByRole("button", { name: "Create MCP Token" }));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(ORG_ID, PROJ_ID, {
        name: "Claude Desktop",
        expires_in_days: 90,
        scopes: ["knowledge:read", "oske:read", "investigations:read"],
      });
    });

    expect(
      await screen.findByText("opmcp_wxyz5678_full_one_time_secret_value"),
    ).toBeInTheDocument();
    expect(screen.getByText(/will never be shown again/i)).toBeInTheDocument();

    // Copy token button copies full secret cleanly
    fireEvent.click(screen.getByRole("button", { name: "Copy Token" }));
    expect(writeText).toHaveBeenCalledWith("opmcp_wxyz5678_full_one_time_secret_value");

    // Dismiss clears one-time secret while keeping metadata row
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(
      screen.queryByText("opmcp_wxyz5678_full_one_time_secret_value"),
    ).not.toBeInTheDocument();
    expect(await screen.findByText("Claude Desktop")).toBeInTheDocument();

    // Revoke Cursor Local token
    fireEvent.click(screen.getByRole("button", { name: "Revoke token Cursor Local" }));
    await waitFor(() => {
      expect(revokeSpy).toHaveBeenCalledWith(ORG_ID, PROJ_ID, existingMeta.id);
    });
    expect(await screen.findByText("Revoked")).toBeInTheDocument();
  });

  it("renders loading, empty, and error states for personal MCP tokens", async () => {
    vi.spyOn(mcpTokenService, "listProjectMcpTokens")
      .mockRejectedValueOnce(new Error("Token list failed"))
      .mockResolvedValueOnce({ items: [], total: 0 });

    render(<TestMcpApp />);

    expect(
      await screen.findByText(/Unable to load MCP tokens: Token list failed/i),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Reload" }));
    expect(await screen.findByText("No personal MCP tokens")).toBeInTheDocument();
  });
});
