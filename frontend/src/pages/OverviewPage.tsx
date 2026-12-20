import { useState } from "react";
import { Link } from "react-router-dom";
import {
  Activity,
  ArrowUpRight,
  ExternalLink,
  FolderGit2,
  FolderKanban,
  Plus,
  RefreshCw,
  SearchCode,
  ShieldCheck,
} from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusIndicator } from "@/components/ui/status-indicator";
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
import { CreateProjectDialog } from "@/features/projects/CreateProjectDialog";
import { ProjectStatusBadge } from "@/features/projects/ProjectStatusBadge";
import { RepositoryStatusBadge } from "@/features/repositories/RepositoryStatusBadge";
import { useHealthStatus } from "@/hooks/useHealthStatus";
import { useActiveOrganization } from "@/hooks/useOrganizations";
import { useProjects } from "@/hooks/useProjects";
import { useOrganizationRepositories } from "@/hooks/useRepositories";
import { env } from "@/lib/env";

const PLACEHOLDER_METRIC_SLOTS = [
  {
    label: "Active Investigations",
    icon: SearchCode,
    note: "Awaiting LangGraph investigation engine",
  },
  {
    label: "Pending Approvals",
    icon: ShieldCheck,
    note: "Human-in-the-loop gate inactive",
  },
] as const;

export function OverviewPage() {
  const healthQuery = useHealthStatus();
  const { activeOrganization, isLoading: orgLoading } = useActiveOrganization();
  const activeOrgId = activeOrganization?.id ?? null;

  const activeProjectsQuery = useProjects(activeOrgId, { status: "active", limit: 1 });
  const archivedProjectsQuery = useProjects(activeOrgId, { status: "archived", limit: 1 });
  const recentProjectsQuery = useProjects(activeOrgId, { limit: 5 });
  const orgReposQuery = useOrganizationRepositories(activeOrgId, { limit: 5 });

  const [createProjectOpen, setCreateProjectOpen] = useState(false);

  const canCreateProject =
    activeOrganization?.role === "owner" ||
    activeOrganization?.role === "admin" ||
    activeOrganization?.role === "member";

  const activeCount = activeProjectsQuery.data?.total;
  const archivedCount = archivedProjectsQuery.data?.total;
  const recentProjects = recentProjectsQuery.data?.items ?? [];
  const connectedRepoTotal = orgReposQuery.data?.total;
  const recentRepos = orgReposQuery.data?.items ?? [];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Overview Dashboard"
        description={
          activeOrganization
            ? `Workspace summary for ${activeOrganization.name}. Real project counts, connected repositories, and recent workspaces are live; investigation metrics remain offline until later tasks.`
            : "Operational readiness and workspace overview. Select or create an organization workspace to manage projects and members."
        }
        badge={
          activeOrganization ? (
            <div className="flex items-center gap-2">
              <Badge variant="info" className="font-mono">
                {activeOrganization.name}
              </Badge>
              <Badge variant="secondary" className="capitalize">
                {activeOrganization.role}
              </Badge>
            </div>
          ) : (
            <Badge variant="info" className="font-mono">
              Workspace Setup
            </Badge>
          )
        }
        actions={
          <div className="flex items-center gap-2">
            {activeOrganization && canCreateProject && (
              <Button
                type="button"
                size="sm"
                onClick={() => setCreateProjectOpen(true)}
              >
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                New Project
              </Button>
            )}
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => healthQuery.refetch()}
              disabled={healthQuery.isFetching}
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${healthQuery.isFetching ? "animate-spin" : ""}`}
                aria-hidden="true"
              />
              Check API
            </Button>
          </div>
        }
      />

      {/* Live Backend API Health */}
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 pb-3">
          <div className="space-y-1">
            <CardTitle>Backend Service Connectivity</CardTitle>
            <CardDescription>
              Live status fetched from{" "}
              <code className="rounded bg-[var(--bg-canvas)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-primary)]">
                {env.apiBaseUrl}/api/v1/health
              </code>
            </CardDescription>
          </div>
          {healthQuery.isLoading ? (
            <StatusIndicator tone="active" label="Connecting" pulse />
          ) : healthQuery.isError ? (
            <StatusIndicator tone="error" label="Unreachable" />
          ) : (
            <StatusIndicator tone="healthy" label="Operational" />
          )}
        </CardHeader>

        <CardContent>
          {healthQuery.isLoading && (
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
          )}

          {healthQuery.isError && (
            <div
              role="status"
              className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-rose-500/25 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
            >
              <span>Backend unreachable: {healthQuery.error.message}</span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => healthQuery.refetch()}
              >
                Retry
              </Button>
            </div>
          )}

          {healthQuery.isSuccess && (
            <dl className="grid grid-cols-2 gap-4 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-4 sm:grid-cols-4">
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">Status</dt>
                <dd className="mt-1 font-mono text-sm font-medium text-emerald-300">
                  {healthQuery.data.status}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">Service</dt>
                <dd className="mt-1 text-sm font-medium text-[var(--text-primary)]">
                  {healthQuery.data.service}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">Version</dt>
                <dd className="mt-1 font-mono text-sm text-[var(--text-primary)]">
                  {healthQuery.data.version}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">Environment</dt>
                <dd className="mt-1 font-mono text-sm text-[var(--text-primary)]">
                  {healthQuery.data.environment}
                </dd>
              </div>
            </dl>
          )}
        </CardContent>
      </Card>

      {!orgLoading && !activeOrganization ? (
        <NoOrganizationState />
      ) : (
        <>
          {/* Live Project & Repository Metrics + Honest Future Telemetry Slots */}
          <section
            aria-label="Workspace telemetry slots"
            className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4"
          >
            <Card>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-xs font-medium text-[var(--text-secondary)]">
                  Active Projects
                </CardTitle>
                <FolderKanban className="h-4 w-4 text-sky-400" aria-hidden="true" />
              </CardHeader>
              <CardContent>
                {activeProjectsQuery.isLoading || orgLoading ? (
                  <Skeleton className="h-8 w-16" />
                ) : activeProjectsQuery.isError ? (
                  <p className="font-mono text-2xl font-semibold text-[var(--text-muted)]">—</p>
                ) : (
                  <p className="font-mono text-2xl font-semibold text-[var(--text-primary)]">
                    {activeCount ?? 0}
                  </p>
                )}
                <p className="mt-1 text-[11px] text-[var(--text-muted)]">
                  {archivedProjectsQuery.isSuccess
                    ? `${archivedCount ?? 0} archived in workspace`
                    : "Tenant-scoped projects"}
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-xs font-medium text-[var(--text-secondary)]">
                  Connected Repositories
                </CardTitle>
                <FolderGit2 className="h-4 w-4 text-sky-400" aria-hidden="true" />
              </CardHeader>
              <CardContent>
                {orgReposQuery.isLoading || orgLoading ? (
                  <Skeleton className="h-8 w-16" />
                ) : orgReposQuery.isError ? (
                  <p className="font-mono text-2xl font-semibold text-[var(--text-muted)]">—</p>
                ) : (
                  <p className="font-mono text-2xl font-semibold text-[var(--text-primary)]">
                    {connectedRepoTotal ?? 0}
                  </p>
                )}
                <p className="mt-1 text-[11px] text-[var(--text-muted)]">
                  Linked via GitHub App installations
                </p>
              </CardContent>
            </Card>

            {PLACEHOLDER_METRIC_SLOTS.map((slot) => {
              const Icon = slot.icon;
              return (
                <Card key={slot.label}>
                  <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                    <CardTitle className="text-xs font-medium text-[var(--text-secondary)]">
                      {slot.label}
                    </CardTitle>
                    <Icon className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                  </CardHeader>
                  <CardContent>
                    <p className="font-mono text-2xl font-semibold text-[var(--text-muted)]">—</p>
                    <p className="mt-1 text-[11px] text-[var(--text-muted)]">{slot.note}</p>
                  </CardContent>
                </Card>
              );
            })}
          </section>

          {/* Recent Projects, Recent Connected Repositories & Recent Activity */}
          <div className="grid gap-6 lg:grid-cols-2">
            <Card>
              <CardHeader className="flex flex-row items-start justify-between gap-2 space-y-0">
                <div>
                  <CardTitle>Recent Projects</CardTitle>
                  <CardDescription>
                    Projects inside {activeOrganization?.name ?? "your workspace"}.
                  </CardDescription>
                </div>
                <Link
                  to="/projects"
                  className="inline-flex items-center gap-1 text-xs font-medium text-sky-400 hover:text-sky-300"
                >
                  View all
                  <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
                </Link>
              </CardHeader>
              <CardContent>
                {recentProjectsQuery.isLoading || orgLoading ? (
                  <div className="space-y-2.5">
                    <Skeleton className="h-14 w-full rounded-md" />
                    <Skeleton className="h-14 w-full rounded-md" />
                    <Skeleton className="h-14 w-full rounded-md" />
                  </div>
                ) : recentProjectsQuery.isError ? (
                  <div
                    role="alert"
                    className="flex items-center justify-between gap-3 rounded-md border border-rose-500/25 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
                  >
                    <span>Failed to load projects: {recentProjectsQuery.error.message}</span>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => recentProjectsQuery.refetch()}
                    >
                      Retry
                    </Button>
                  </div>
                ) : recentProjects.length === 0 ? (
                  <EmptyState
                    icon={FolderKanban}
                    title="No projects in this workspace yet"
                    description={
                      canCreateProject
                        ? "Create your first project to organize repositories, docs, and investigations."
                        : "Members, admins, or owners can create projects inside this organization."
                    }
                    action={
                      canCreateProject ? (
                        <Button
                          type="button"
                          size="sm"
                          onClick={() => setCreateProjectOpen(true)}
                        >
                          <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                          Create project
                        </Button>
                      ) : undefined
                    }
                  />
                ) : (
                  <ul className="divide-y divide-[var(--border-subtle)] rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
                    {recentProjects.map((project) => (
                      <li key={project.id}>
                        <Link
                          to={`/projects/${project.id}`}
                          className="flex items-center justify-between gap-3 px-3.5 py-2.5 transition-colors hover:bg-[var(--bg-surface-elevated)]/60"
                        >
                          <div className="min-w-0">
                            <p className="truncate text-sm font-medium text-[var(--text-primary)]">
                              {project.name}
                            </p>
                            <p className="truncate font-mono text-[11px] text-[var(--text-muted)]">
                              {project.slug}
                            </p>
                          </div>
                          <ProjectStatusBadge status={project.status} />
                        </Link>
                      </li>
                    ))}
                  </ul>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="flex flex-row items-start justify-between gap-2 space-y-0">
                <div>
                  <CardTitle>Connected Repositories</CardTitle>
                  <CardDescription>
                    Recently linked repositories in {activeOrganization?.name ?? "your workspace"}.
                  </CardDescription>
                </div>
                <Link
                  to="/repositories"
                  className="inline-flex items-center gap-1 text-xs font-medium text-sky-400 hover:text-sky-300"
                >
                  Explore
                  <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
                </Link>
              </CardHeader>
              <CardContent>
                {orgReposQuery.isLoading || orgLoading ? (
                  <div className="space-y-2.5">
                    <Skeleton className="h-14 w-full rounded-md" />
                    <Skeleton className="h-14 w-full rounded-md" />
                  </div>
                ) : orgReposQuery.isError ? (
                  <div
                    role="alert"
                    className="flex items-center justify-between gap-3 rounded-md border border-rose-500/25 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
                  >
                    <span>Failed to load repositories: {orgReposQuery.error.message}</span>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => orgReposQuery.refetch()}
                    >
                      Retry
                    </Button>
                  </div>
                ) : recentRepos.length === 0 ? (
                  <EmptyState
                    icon={FolderGit2}
                    title="No repositories connected yet"
                    description="Connect a GitHub App installation and link repositories to start organizing your codebases."
                    action={
                      <Link
                        to="/repositories"
                        className="inline-flex h-8 items-center justify-center rounded-md border border-[var(--border-subtle)] px-3 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-elevated)] hover:text-[var(--text-primary)]"
                      >
                        Open Repositories
                      </Link>
                    }
                  />
                ) : (
                  <ul className="divide-y divide-[var(--border-subtle)] rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
                    {recentRepos.map((repo) => (
                      <li
                        key={repo.id}
                        className="flex items-center justify-between gap-3 px-3.5 py-2.5"
                      >
                        <div className="min-w-0">
                          <a
                            href={repo.html_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 truncate font-mono text-xs font-medium text-[var(--text-primary)] hover:text-sky-300"
                          >
                            {repo.full_name}
                            <ExternalLink className="h-3 w-3 shrink-0 text-[var(--text-muted)]" />
                          </a>
                          <p className="truncate font-mono text-[11px] text-[var(--text-muted)]">
                            branch: {repo.default_branch}
                          </p>
                        </div>
                        <RepositoryStatusBadge status={repo.index_status} />
                      </li>
                    ))}
                  </ul>
                )}
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Recent Activity</CardTitle>
              <CardDescription>
                Live investigation runs, repository sync events, and approval actions.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <EmptyState
                icon={Activity}
                title="No activity recorded yet"
                description="Investigation runs and repository indexing events will stream here once workspace workflows are enabled."
              />
            </CardContent>
          </Card>
        </>
      )}

      {activeOrganization && (
        <CreateProjectDialog
          orgId={activeOrganization.id}
          open={createProjectOpen}
          onOpenChange={setCreateProjectOpen}
        />
      )}
    </div>
  );
}
