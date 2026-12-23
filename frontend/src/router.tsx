import { createBrowserRouter } from "react-router-dom";

import { GuestOnlyRoute } from "@/components/auth/GuestOnlyRoute";
import { ProtectedRoute } from "@/components/auth/ProtectedRoute";
import { AppShell } from "@/components/layout/AppShell";
import { ApprovalsPage } from "@/pages/ApprovalsPage";
import { HistoryPage } from "@/pages/HistoryPage";
import { IntegrationsPage } from "@/pages/IntegrationsPage";
import { InvestigationDetailPage } from "@/pages/InvestigationDetailPage";
import { InvestigationsPage } from "@/pages/InvestigationsPage";
import { LoginPage } from "@/pages/LoginPage";
import { NotFoundPage } from "@/pages/NotFoundPage";
import { OverviewPage } from "@/pages/OverviewPage";
import { ProjectDetailPage } from "@/pages/ProjectDetailPage";
import { ProjectsPage } from "@/pages/ProjectsPage";
import { RegisterPage } from "@/pages/RegisterPage";
import { RepositoriesPage } from "@/pages/RepositoriesPage";
import { SettingsPage } from "@/pages/SettingsPage";

export const routes = [
  {
    element: <GuestOnlyRoute />,
    children: [
      { path: "/login", element: <LoginPage /> },
      { path: "/register", element: <RegisterPage /> },
    ],
  },
  {
    element: <ProtectedRoute />,
    children: [
      {
        path: "/",
        element: <AppShell />,
        children: [
          { index: true, element: <OverviewPage /> },
          { path: "projects", element: <ProjectsPage /> },
          { path: "projects/:projectId", element: <ProjectDetailPage /> },
          {
            path: "projects/:projectId/investigations",
            element: <InvestigationsPage />,
          },
          {
            path: "projects/:projectId/investigations/:investigationId",
            element: <InvestigationDetailPage />,
          },
          { path: "repositories", element: <RepositoriesPage /> },
          { path: "investigations", element: <InvestigationsPage /> },
          { path: "history", element: <HistoryPage /> },
          { path: "approvals", element: <ApprovalsPage /> },
          { path: "integrations", element: <IntegrationsPage /> },
          { path: "settings", element: <SettingsPage /> },
          { path: "*", element: <NotFoundPage /> },
        ],
      },
    ],
  },
];

export const router = createBrowserRouter(routes);
