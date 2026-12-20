import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MotionConfig } from "framer-motion";
import { MemoryRouter, useRoutes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { routes } from "@/router";
import { apiClient, clearClientCsrfCache } from "@/services/apiClient";
import * as authService from "@/services/authService";
import * as healthService from "@/services/healthService";
import * as integrationService from "@/services/integrationService";
import * as organizationService from "@/services/organizationService";
import * as projectService from "@/services/projectService";
import * as repositoryService from "@/services/repositoryService";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import type { AuthenticatedUser } from "@/types/auth";

const SAMPLE_USER: AuthenticatedUser = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "dev@opspilot.local",
  full_name: "Dev User",
  is_active: true,
  created_at: "2026-11-26T00:00:00Z",
  organizations: [
    {
      organization_id: "22222222-2222-2222-2222-222222222222",
      organization_name: "Dev Workspace",
      organization_slug: "dev-workspace",
      role: "owner",
    },
  ],
};

function AuthTestHarness({ initialEntries = ["/login"] }: { initialEntries?: string[] }) {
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

describe("Authentication Pages & Session Client", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    clearClientCsrfCache();
    useWorkspaceStore.getState().clearActiveOrganization();
    vi.spyOn(organizationService, "listOrganizations").mockResolvedValue([
      {
        id: "22222222-2222-2222-2222-222222222222",
        name: "Dev Workspace",
        slug: "dev-workspace",
        role: "owner",
        project_count: 0,
        created_at: "2026-11-26T00:00:00Z",
        updated_at: "2026-11-26T00:00:00Z",
      },
    ]);
    vi.spyOn(projectService, "listProjects").mockResolvedValue({
      items: [],
      total: 0,
      limit: 12,
      offset: 0,
    });
    vi.spyOn(integrationService, "listIntegrations").mockResolvedValue([]);
    vi.spyOn(repositoryService, "listOrganizationRepositories").mockResolvedValue({
      items: [],
      total: 0,
      limit: 12,
      offset: 0,
    });
  });

  it("submits login credentials and navigates to the protected Overview page", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(null);
    const loginSpy = vi.spyOn(authService, "login").mockResolvedValue(SAMPLE_USER);
    vi.spyOn(healthService, "fetchHealth").mockResolvedValue({
      status: "ok",
      service: "OpsPilot API",
      version: "0.1.0",
      environment: "test",
    });

    render(<AuthTestHarness initialEntries={["/login"]} />);

    await screen.findByRole("heading", { name: "Sign in to OpsPilot" });

    fireEvent.change(screen.getByLabelText("Email address"), {
      target: { value: "dev@opspilot.local" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "StrongPass123!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => {
      expect(loginSpy).toHaveBeenCalledWith(
        {
          email: "dev@opspilot.local",
          password: "StrongPass123!",
        },
        expect.anything(),
      );
    });

    expect(
      await screen.findByRole("heading", { name: "Overview Dashboard" }),
    ).toBeInTheDocument();
  });

  it("validates registration inputs and registers a user with optional organization", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(null);
    const registerSpy = vi.spyOn(authService, "register").mockResolvedValue(SAMPLE_USER);
    vi.spyOn(healthService, "fetchHealth").mockResolvedValue({
      status: "ok",
      service: "OpsPilot API",
      version: "0.1.0",
      environment: "test",
    });

    render(<AuthTestHarness initialEntries={["/register"]} />);

    await screen.findByRole("heading", { name: "Create your OpsPilot account" });

    fireEvent.change(screen.getByLabelText("Full name"), {
      target: { value: "Dev User" },
    });
    fireEvent.change(screen.getByLabelText(/Organization/i), {
      target: { value: "Dev Workspace" },
    });
    fireEvent.change(screen.getByLabelText("Email address"), {
      target: { value: "dev@opspilot.local" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "short" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create account" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Password must be at least 8 characters long.",
    );
    expect(registerSpy).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "StrongPass123!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create account" }));

    await waitFor(() => {
      expect(registerSpy).toHaveBeenCalledWith(
        {
          full_name: "Dev User",
          email: "dev@opspilot.local",
          password: "StrongPass123!",
          organization_name: "Dev Workspace",
        },
        expect.anything(),
      );
    });

    expect(
      await screen.findByRole("heading", { name: "Overview Dashboard" }),
    ).toBeInTheDocument();
  });

  it("logs out from the user dialog and redirects back to /login", async () => {
    vi.spyOn(authService, "fetchCurrentUser").mockResolvedValue(SAMPLE_USER);
    const logoutSpy = vi
      .spyOn(authService, "logout")
      .mockResolvedValue({ message: "Logged out successfully." });
    vi.spyOn(healthService, "fetchHealth").mockResolvedValue({
      status: "ok",
      service: "OpsPilot API",
      version: "0.1.0",
      environment: "test",
    });

    render(<AuthTestHarness initialEntries={["/"]} />);

    await screen.findByRole("heading", { name: "Overview Dashboard" });
    fireEvent.click(screen.getByRole("button", { name: "User account menu" }));
    fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));

    await waitFor(() => {
      expect(logoutSpy).toHaveBeenCalledTimes(1);
    });
    expect(
      await screen.findByRole("heading", { name: "Sign in to OpsPilot" }),
    ).toBeInTheDocument();
  });

  it("attaches credentials, CSRF header, and performs single-flight 401 refresh retry", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: "Expired" }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ csrf_token: "nonce.sig" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(SAMPLE_USER), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(SAMPLE_USER), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );

    const user = await apiClient.get<AuthenticatedUser>("/api/v1/auth/me");

    expect(user.email).toBe("dev@opspilot.local");
    expect(fetchMock).toHaveBeenCalledTimes(4);

    // Original call used credentials: "include"
    expect(fetchMock.mock.calls[0]?.[1]?.credentials).toBe("include");

    // Refresh call sent X-CSRF-Token header
    const refreshHeaders = fetchMock.mock.calls[2]?.[1]?.headers as Record<string, string>;
    expect(refreshHeaders["X-CSRF-Token"]).toBe("nonce.sig");
  });
});
