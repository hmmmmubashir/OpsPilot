import { useState } from "react";
import { Link } from "react-router-dom";
import { useQueries } from "@tanstack/react-query";
import {
  Activity,
  ArrowUpRight,
  BookOpen,
  ExternalLink,
  FileText,
  FolderGit2,
  FolderKanban,
  Loader2,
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
import { formatDateTime } from "@/features/ingestion/formatters";
import { IngestionStatusBadge } from "@/features/ingestion/IngestionStatusBadge";
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
import { CreateProjectDialog } from "@/features/projects/CreateProjectDialog";
import { ProjectStatusBadge } from "@/features/projects/ProjectStatusBadge";
import { RepositoryStatusBadge } from "@/features/repositories/RepositoryStatusBadge";
import { documentKeys, ingestionJobKeys } from "@/hooks/ingestionKeys";
import { useHealthStatus } from "@/hooks/useHealthStatus";
import { INGESTION_POLL_INTERVAL_MS } from "@/hooks/useIngestionJobs";
import { useActiveOrganization } from "@/hooks/useOrganizations";
import { useProjects } from "@/hooks/useProjects";
import { useOrganizationRepositories } from "@/hooks/useRepositories";
import { env } from "@/lib/env";
import * as documentService from "@/services/documentService";
import * as ingestionService from "@/services/ingestionService";
import { isActiveIngestionStatus, type IngestionJob } from "@/types/ingestion";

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

  const recentProjects = recentProjectsQuery.data?.items ?? [];
  const totalProjectCount = recentProjectsQuery.data?.total ?? recentProjects.length;
  const projectsSubsetCapped = totalProjectCount > recentProjects.length;

  const extractedDocsQueries = useQueries({
    queries:
      activeOrgId && recentProjects.length > 0
        ? recentProjects.map((project) => ({
            queryKey: documentKeys.projectList(activeOrgId, project.id, {
              source_type: "uploaded_doc",
              status: "extracted",
              limit: 1,
            }),
            queryFn: ({ signal }: { signal: AbortSignal }) =>
              documentService.listProjectDocuments(
                activeOrgId,
                project.id,
                { source_type: "uploaded_doc", status: "extracted", limit: 1 },
                signal,
              ),
            staleTime: 15_000,
          }))
        : [],
  });

  const projectJobQueries = useQueries({
    queries:
      activeOrgId && recentProjects.length > 0
        ? recentProjects.map((project) => ({
            queryKey: ingestionJobKeys.projectList(activeOrgId, project.id, {
              limit: 10,
            }),
            queryFn: ({ signal }: { signal: AbortSignal }) =>
              ingestionService.listProjectIngestionJobs(
                activeOrgId,
                project.id,
                { limit: 10 },
                signal,
              ),
            staleTime: 5_000,
            refetchIntervalInBackground: false as const,
            refetchInterval: (query: { state: { data?: { items: IngestionJob[] } } }) => {
              const items = query.state.data?.items;
              return items?.some((j) => isActiveIngestionStatus(j.status))
                ? INGESTION_POLL_INTERVAL_MS
                : false;
            },
          }))
        : [],
  });

  const activeCount = activeProjectsQuery.data?.total;
  const archivedCount = archivedProjectsQuery.data?.total;
  const connectedRepoTotal = orgReposQuery.data?.total;
  const recentRepos = orgReposQuery.data?.items ?? [];

  const docsLoading =
    recentProjectsQuery.isLoading || extractedDocsQueries.some((q) => q.isLoading);
  const docsErrored =
    recentProjects.length > 0 && extractedDocsQueries.every((q) => q.isError);
  const extractedDocsTotal = extractedDocsQueries.reduce(
    (sum, q) => sum + (q.data?.total ?? 0),
    0,
  );

  const jobsLoading =
    recentProjectsQuery.isLoading || projectJobQueries.some((q) => q.isLoading);
  const jobsErrored =
    recentProjects.length > 0 && projectJobQueries.every((q) => q.isError);
  const allRecentJobs = projectJobQueries
    .flatMap((q) => q.data?.items ?? [])
    .sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());
  const activeIngestionJobCount = allRecentJobs.filter((job) =>
    isActiveIngestionStatus(job.status),
  ).length;
  const topRecentJobs = allRecentJobs.slice(0, 6);
  const projectsById = new Map(recentProjects.map((project) => [project.id, project]));
  const reposById = new Map(recentRepos.map((repo) => [repo.id, repo]));

  return (
    <div className="space-y-6">
      <PageHeader
        title="Overview Dashboard"
        description={
          activeOrganization
            ? `Workspace summary for ${activeOrganization.name}. Live project, repository, documentation, and ingestion telemetry below; investigation metrics await Task 08+.`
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

            <Card>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-xs font-medium text-[var(--text-secondary)]">
                  Extracted Documents
                </CardTitle>
                <BookOpen className="h-4 w-4 text-sky-400" aria-hidden="true" />
              </CardHeader>
              <CardContent>
                {docsLoading || orgLoading ? (
                  <Skeleton className="h-8 w-16" />
                ) : docsErrored ? (
                  <p className="font-mono text-2xl font-semibold text-[var(--text-muted)]">—</p>
                ) : (
                  <p className="font-mono text-2xl font-semibold text-[var(--text-primary)]">
                    {extractedDocsTotal}
                  </p>
                )}
                <p className="mt-1 text-[11px] text-[var(--text-muted)]">
                  {recentProjects.length === 0
                    ? "Upload docs inside a project"
                    : projectsSubsetCapped
                      ? `Across latest ${recentProjects.length} projects`
                      : "Uploaded & parsed technical docs"}
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-xs font-medium text-[var(--text-secondary)]">
                  Active Ingestion Jobs
                </CardTitle>
                {activeIngestionJobCount > 0 ? (
                  <Loader2 className="h-4 w-4 animate-spin text-sky-400" aria-hidden="true" />
                ) : (
                  <Activity className="h-4 w-4 text-sky-400" aria-hidden="true" />
                )}
              </CardHeader>
              <CardContent>
                {jobsLoading || orgLoading ? (
                  <Skeleton className="h-8 w-16" />
                ) : jobsErrored ? (
                  <p className="font-mono text-2xl font-semibold text-[var(--text-muted)]">—</p>
                ) : (
                  <p className="font-mono text-2xl font-semibold text-[var(--text-primary)]">
                    {activeIngestionJobCount}
                  </p>
                )}
                <p className="mt-1 text-[11px] text-[var(--text-muted)]">
                  {projectsSubsetCapped
                    ? `Queued or running in latest ${recentProjects.length} projects`
                    : "Queued or running repo sync & doc extraction"}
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
              <CardTitle>Recent Ingestion Activity</CardTitle>
              <CardDescription>
                Latest repository synchronization and documentation extraction runs across{" "}
                {projectsSubsetCapped
                  ? `the most recent ${recentProjects.length} projects in ${activeOrganization?.name ?? "your workspace"}`
                  : `${activeOrganization?.name ?? "your workspace"}`}
                . Vector indexing and AI investigations remain offline until later tasks.
              </CardDescription>
            </CardHeader>
            <CardContent>
              {jobsLoading || orgLoading ? (
                <div className="space-y-2.5">
                  <Skeleton className="h-12 w-full rounded-md" />
                  <Skeleton className="h-12 w-full rounded-md" />
                </div>
              ) : jobsErrored ? (
                <div
                  role="status"
                  className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 py-3 text-xs text-[var(--text-muted)]"
                >
                  Unable to load recent ingestion activity right now.
                </div>
              ) : topRecentJobs.length === 0 ? (
                <EmptyState
                  icon={Activity}
                  title="No ingestion activity recorded yet"
                  description="Synchronize a connected repository or upload documentation inside a project to monitor background jobs here."
                />
              ) : (
                <ul className="divide-y divide-[var(--border-subtle)] rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
                  {topRecentJobs.map((job) => {
                    const project = projectsById.get(job.project_id);
                    const repo = job.repository_id ? reposById.get(job.repository_id) : undefined;
                    return (
                      <li
                        key={job.id}
                        className="flex flex-col justify-between gap-2 px-4 py-3 sm:flex-row sm:items-center"
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            {job.job_type === "repo_sync" ? (
                              <FolderGit2 className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                            ) : (
                              <FileText className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                            )}
                            <span className="text-xs font-medium text-[var(--text-primary)]">
                              {job.job_type === "repo_sync"
                                ? repo?.full_name ?? "Repository Sync"
                                : "Document Extraction"}
                            </span>
                            {project && (
                              <Link
                                to={`/projects/${project.id}`}
                                className="text-[11px] font-medium text-sky-400 hover:text-sky-300"
                              >
                                {project.name}
                              </Link>
                            )}
                            <IngestionStatusBadge status={job.status} />
                          </div>
                          <p className="font-mono text-[11px] text-[var(--text-muted)]">
                            {job.processed_items}/{job.total_items} processed
                            {job.skipped_items > 0 ? ` · ${job.skipped_items} skipped` : ""}
                            {job.failed_items > 0 ? ` · ${job.failed_items} failed` : ""}
                            {job.error_message ? ` · ${job.error_message}` : ""}
                          </p>
                        </div>
                        <span className="shrink-0 text-[11px] text-[var(--text-muted)]">
                          {formatDateTime(job.completed_at ?? job.started_at ?? job.created_at)}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              )}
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
