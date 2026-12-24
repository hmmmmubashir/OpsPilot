import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import {
  AlertCircle,
  Archive,
  ArchiveRestore,
  ArrowLeft,
  ArrowRight,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  FolderGit2,
  Lock,
  Pencil,
  Plus,
  RefreshCw,
  SearchCode,
  Trash2,
  Unlink,
  Unlock,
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
import {
  DocumentationSourcesSection,
} from "@/features/ingestion/DocumentationSourcesSection";
import {
  formatDateTime,
  formatSyncErrorMessage,
  shortSha,
} from "@/features/ingestion/formatters";
import { ProjectIngestionActivityCard } from "@/features/ingestion/ProjectIngestionActivityCard";
import { RepositorySyncPanel } from "@/features/ingestion/RepositorySyncPanel";
import { InvestigationStatusBadge } from "@/features/investigations/InvestigationStatusBadge";
import { formatDurationMs } from "@/features/investigations/formatters";
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
import { DeleteProjectDialog } from "@/features/projects/DeleteProjectDialog";
import { EditProjectDialog } from "@/features/projects/EditProjectDialog";
import { ProjectMcpTokensCard } from "@/features/projects/ProjectMcpTokensCard";
import { ProjectStatusBadge } from "@/features/projects/ProjectStatusBadge";
import { ConnectRepositoryDialog } from "@/features/repositories/ConnectRepositoryDialog";
import { RemoveRepositoryDialog } from "@/features/repositories/RemoveRepositoryDialog";
import { RepositoryStatusBadge } from "@/features/repositories/RepositoryStatusBadge";
import { useProjectInvestigations } from "@/hooks/useInvestigations";
import { useActiveOrganization } from "@/hooks/useOrganizations";
import { useProjectDetail, useUpdateProject } from "@/hooks/useProjects";
import { useProjectRepositories } from "@/hooks/useRepositories";
import { useTriggerRepositorySync } from "@/hooks/useRepositorySync";
import { ApiClientError } from "@/types/api";
import type { Repository } from "@/types/repository";

function formatTimestamp(value: string): string {
  return new Date(value).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

export function ProjectDetailPage() {
  const { projectId } = useParams<{ projectId: string }>();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();

  const {
    activeOrganization,
    isLoading: orgLoading,
  } = useActiveOrganization();

  const orgId = activeOrganization?.id ?? null;
  const projectQuery = useProjectDetail(orgId, projectId);
  const projectReposQuery = useProjectRepositories(orgId, projectId, { limit: 100 });
  const investigationsQuery = useProjectInvestigations(orgId, projectId, { limit: 5 });
  const updateMutation = useUpdateProject(orgId ?? "", projectId ?? "");
  const quickSyncMutation = useTriggerRepositorySync(orgId ?? "", projectId ?? "");

  const [editOpen, setEditOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [connectRepoOpen, setConnectRepoOpen] = useState(false);
  const [repoToRemove, setRepoToRemove] = useState<Repository | null>(null);
  const [quickSyncError, setQuickSyncError] = useState<string | null>(null);
  const [syncingRepoId, setSyncingRepoId] = useState<string | null>(null);
  const [expandedRepoId, setExpandedRepoId] = useState<string | null>(() =>
    searchParams.get("repo"),
  );

  useEffect(() => {
    setExpandedRepoId(searchParams.get("repo"));
    setQuickSyncError(null);
    setSyncingRepoId(null);
  }, [orgId, projectId, searchParams]);

  if (orgLoading || (orgId && projectQuery.isLoading)) {
    return (
      <div className="space-y-6" aria-label="Loading project details">
        <Skeleton className="h-4 w-28" />
        <Skeleton className="h-9 w-72" />
        <Skeleton className="h-48 w-full rounded-lg" />
      </div>
    );
  }

  if (!activeOrganization) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Project Detail"
          description="Select or create an organization workspace to view projects."
        />
        <NoOrganizationState />
      </div>
    );
  }

  if (projectQuery.isError) {
    const status =
      projectQuery.error instanceof ApiClientError ? projectQuery.error.status : undefined;
    const isNotFound = status === 404;
    const isForbidden = status === 403;

    return (
      <div className="space-y-6">
        <div>
          <Link
            to="/projects"
            className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
          >
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
            Back to projects
          </Link>
        </div>

        <Card className="border-rose-500/30">
          <CardContent className="flex flex-col items-start justify-between gap-4 p-6 sm:flex-row sm:items-center">
            <div className="flex items-start gap-3">
              <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" aria-hidden="true" />
              <div>
                <p className="text-sm font-semibold text-[var(--text-primary)]">
                  {isNotFound
                    ? "Project not found"
                    : isForbidden
                      ? "Access restricted"
                      : "Unable to load project"}
                </p>
                <p className="mt-1 text-xs text-[var(--text-secondary)]">
                  {isNotFound
                    ? `This project does not exist inside ${activeOrganization.name} or you no longer have access.`
                    : projectQuery.error.message}
                </p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              {!isNotFound && !isForbidden && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => projectQuery.refetch()}
                >
                  <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                  Retry
                </Button>
              )}
              <Link
                to="/projects"
                className="inline-flex h-8 items-center justify-center rounded-md border border-[var(--border-subtle)] bg-transparent px-3 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-elevated)] hover:text-[var(--text-primary)]"
              >
                All projects
              </Link>
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  const project = projectQuery.data;
  if (!project) {
    return null;
  }

  const canEdit =
    activeOrganization.role === "owner" ||
    activeOrganization.role === "admin" ||
    activeOrganization.role === "member";
  const canDelete =
    activeOrganization.role === "owner" || activeOrganization.role === "admin";

  const isArchived = project.status === "archived";
  const linkedRepos = projectReposQuery.data?.items ?? [];

  async function handleToggleArchive() {
    try {
      await updateMutation.mutateAsync({
        status: isArchived ? "active" : "archived",
      });
    } catch {
      // Displayed via updateMutation.error
    }
  }

  async function handleQuickSync(repo: Repository) {
    setQuickSyncError(null);
    setSyncingRepoId(repo.id);
    try {
      await quickSyncMutation.mutateAsync({ repoId: repo.id, force: false });
      setExpandedRepoId(repo.id);
    } catch (error) {
      setQuickSyncError(formatSyncErrorMessage(error));
    } finally {
      setSyncingRepoId(null);
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <Link
          to="/projects"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to projects
        </Link>
      </div>

      <PageHeader
        title={project.name}
        description={project.description ?? "No project description provided."}
        badge={
          <div className="flex items-center gap-2">
            <ProjectStatusBadge status={project.status} />
            <Badge variant="secondary" className="font-mono">
              {project.slug}
            </Badge>
          </div>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {canEdit && (
              <>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setEditOpen(true)}
                >
                  <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
                  Edit
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={updateMutation.isPending}
                  onClick={handleToggleArchive}
                >
                  {isArchived ? (
                    <>
                      <ArchiveRestore className="h-3.5 w-3.5" aria-hidden="true" />
                      {updateMutation.isPending ? "Restoring..." : "Unarchive"}
                    </>
                  ) : (
                    <>
                      <Archive className="h-3.5 w-3.5" aria-hidden="true" />
                      {updateMutation.isPending ? "Archiving..." : "Archive"}
                    </>
                  )}
                </Button>
              </>
            )}

            {canDelete && (
              <Button
                type="button"
                variant="destructive"
                size="sm"
                onClick={() => setDeleteOpen(true)}
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                Delete
              </Button>
            )}
          </div>
        }
      />

      {updateMutation.error && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
          <span>{updateMutation.error.message}</span>
        </div>
      )}

      {/* Metadata Summary */}
      <Card>
        <CardHeader>
          <CardTitle>Project Metadata</CardTitle>
          <CardDescription>
            Tenant boundary and lifecycle metadata for this project inside{" "}
            <span className="font-medium text-[var(--text-primary)]">
              {activeOrganization.name}
            </span>
            .
          </CardDescription>
        </CardHeader>
        <CardContent>
          <dl className="grid gap-4 text-xs sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
              <dt className="text-[11px] uppercase tracking-wider text-[var(--text-muted)]">
                Organization
              </dt>
              <dd className="mt-1 font-medium text-[var(--text-primary)]">
                {activeOrganization.name}
              </dd>
            </div>
            <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
              <dt className="text-[11px] uppercase tracking-wider text-[var(--text-muted)]">
                Project Slug
              </dt>
              <dd className="mt-1 font-mono text-[var(--text-primary)]">{project.slug}</dd>
            </div>
            <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
              <dt className="text-[11px] uppercase tracking-wider text-[var(--text-muted)]">
                Created
              </dt>
              <dd className="mt-1 text-[var(--text-primary)]">
                {formatTimestamp(project.created_at)}
              </dd>
            </div>
            <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
              <dt className="text-[11px] uppercase tracking-wider text-[var(--text-muted)]">
                Last Updated
              </dt>
              <dd className="mt-1 text-[var(--text-primary)]">
                {formatTimestamp(project.updated_at)}
              </dd>
            </div>
          </dl>
        </CardContent>
      </Card>

      {/* Live Connected Repositories */}
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <div className="flex items-center gap-2">
              <CardTitle>Connected Repositories</CardTitle>
              {projectReposQuery.isSuccess && (
                <Badge variant="secondary" className="font-mono">
                  {linkedRepos.length}
                </Badge>
              )}
            </div>
            <CardDescription className="mt-1">
              GitHub repositories linked to this project. Synchronize source files, monitor jobs,
              and browse ingested file metadata.
            </CardDescription>
          </div>
          {canEdit && (
            <Button type="button" size="sm" onClick={() => setConnectRepoOpen(true)}>
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              Connect Repository
            </Button>
          )}
        </CardHeader>
        <CardContent>
          {projectReposQuery.isLoading ? (
            <div className="space-y-2" aria-label="Loading connected repositories">
              <Skeleton className="h-14 w-full rounded-md" />
              <Skeleton className="h-14 w-full rounded-md" />
            </div>
          ) : projectReposQuery.isError ? (
            <div
              role="alert"
              className="flex items-center justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
            >
              <span>Failed to load connected repositories: {projectReposQuery.error.message}</span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => projectReposQuery.refetch()}
              >
                Retry
              </Button>
            </div>
          ) : linkedRepos.length === 0 ? (
            <EmptyState
              icon={FolderGit2}
              title="No repositories connected yet"
              description={
                canEdit
                  ? "Link a GitHub repository from one of your organization's connected GitHub App installations."
                  : "Members, admins, or owners can link GitHub repositories to this project."
              }
              action={
                canEdit ? (
                  <Button type="button" size="sm" onClick={() => setConnectRepoOpen(true)}>
                    <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                    Connect Repository
                  </Button>
                ) : undefined
              }
            />
          ) : (
            <div className="space-y-3">
              {quickSyncError && (
                <div
                  role="alert"
                  className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
                >
                  <AlertCircle
                    className="mt-0.5 h-4 w-4 shrink-0 text-rose-400"
                    aria-hidden="true"
                  />
                  <span>{quickSyncError}</span>
                </div>
              )}

              <ul className="divide-y divide-[var(--border-subtle)] rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
                {linkedRepos.map((repo) => {
                  const isExpanded = expandedRepoId === repo.id;
                  const isQuickSyncing = quickSyncMutation.isPending && syncingRepoId === repo.id;
                  return (
                    <li key={repo.id}>
                      <div className="flex flex-col justify-between gap-3 px-4 py-3 sm:flex-row sm:items-center">
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <a
                              href={repo.html_url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1.5 font-mono text-xs font-medium text-[var(--text-primary)] hover:text-sky-300"
                            >
                              {repo.full_name}
                              <ExternalLink className="h-3 w-3 text-[var(--text-muted)]" />
                            </a>
                            <Badge variant="secondary" className="gap-1 text-[10px]">
                              {repo.is_private ? (
                                <>
                                  <Lock className="h-2.5 w-2.5" aria-hidden="true" />
                                  Private
                                </>
                              ) : (
                                <>
                                  <Unlock className="h-2.5 w-2.5" aria-hidden="true" />
                                  Public
                                </>
                              )}
                            </Badge>
                            <Badge variant="secondary" className="font-mono text-[10px]">
                              {repo.default_branch}
                            </Badge>
                            <RepositoryStatusBadge status={repo.index_status} />
                            {repo.last_indexed_commit_sha && (
                              <Badge variant="secondary" className="font-mono text-[10px]">
                                {shortSha(repo.last_indexed_commit_sha)}
                              </Badge>
                            )}
                          </div>
                          <p className="text-[11px] text-[var(--text-muted)]">
                            Owner: {repo.owner_name}
                            {repo.last_synced_at
                              ? ` · Synced ${formatDateTime(repo.last_synced_at)}`
                              : ""}
                            {repo.description ? ` · ${repo.description}` : ""}
                          </p>
                        </div>

                        <div className="flex flex-wrap items-center gap-2 self-start sm:self-center">
                          {canEdit && !isExpanded && (
                            <Button
                              type="button"
                              size="sm"
                              disabled={
                                isQuickSyncing || repo.integration_id === null
                              }
                              onClick={() => handleQuickSync(repo)}
                            >
                              <RefreshCw
                                className={`h-3.5 w-3.5 ${isQuickSyncing ? "animate-spin" : ""}`}
                                aria-hidden="true"
                              />
                              {isQuickSyncing ? "Queueing..." : "Sync Now"}
                            </Button>
                          )}

                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            aria-expanded={isExpanded}
                            onClick={() =>
                              setExpandedRepoId((prev) => (prev === repo.id ? null : repo.id))
                            }
                          >
                            {isExpanded ? (
                              <>
                                <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
                                Hide Sync & Files
                              </>
                            ) : (
                              <>
                                <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                                Sync & Files
                              </>
                            )}
                          </Button>

                          {canEdit && (
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              className="text-rose-300 hover:bg-rose-500/10 hover:text-rose-200"
                              onClick={() => setRepoToRemove(repo)}
                            >
                              <Unlink className="h-3.5 w-3.5" aria-hidden="true" />
                              Disconnect
                            </Button>
                          )}
                        </div>
                      </div>

                      {isExpanded && (
                        <RepositorySyncPanel
                          orgId={activeOrganization.id}
                          projectId={project.id}
                          repository={repo}
                          canSync={canEdit}
                        />
                      )}
                    </li>
                  );
                })}
              </ul>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Functional Documentation Sources Manager */}
      <DocumentationSourcesSection
        orgId={activeOrganization.id}
        projectId={project.id}
        canModify={canEdit}
      />

      {/* Unified Project Ingestion Activity */}
      <ProjectIngestionActivityCard
        orgId={activeOrganization.id}
        projectId={project.id}
        repositories={linkedRepos}
        canRetry={canEdit}
      />

      {/* Project Investigations */}
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle className="flex items-center gap-2">
              <SearchCode className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
              Investigations
            </CardTitle>
            <CardDescription>
              Evidence-backed AI investigations scoped to this project&apos;s indexed repositories and docs.
            </CardDescription>
          </div>
          <Link
            to={`/projects/${project.id}/investigations`}
            className="inline-flex h-8 shrink-0 items-center justify-center gap-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface-elevated)] px-3 text-xs font-medium text-[var(--text-primary)] transition-colors hover:border-[var(--accent)]/40 hover:text-[var(--accent)]"
          >
            {canEdit ? "Open Investigation Workspace" : "View Investigations"}
            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Link>
        </CardHeader>
        <CardContent>
          {investigationsQuery.isLoading ? (
            <div className="space-y-2.5" aria-label="Loading project investigations">
              <Skeleton className="h-14 w-full rounded-md" />
              <Skeleton className="h-14 w-full rounded-md" />
            </div>
          ) : investigationsQuery.isError ? (
            <div className="flex flex-col items-start justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-300 sm:flex-row sm:items-center">
              <span>
                Unable to load recent investigations: {investigationsQuery.error.message}
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => investigationsQuery.refetch()}
              >
                <RefreshCw className="h-3 w-3" aria-hidden="true" />
                Reload
              </Button>
            </div>
          ) : (investigationsQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              icon={SearchCode}
              title="No investigations run yet"
              description={
                canEdit
                  ? "Start an evidence-backed investigation to trace code symbols, retrieval evidence, and verified findings."
                  : "No investigations have been run in this project yet."
              }
              action={
                canEdit ? (
                  <Link
                    to={`/projects/${project.id}/investigations`}
                    className="inline-flex h-8 items-center justify-center gap-1.5 rounded-md bg-[var(--accent)] px-3 text-xs font-medium text-[var(--accent-foreground)] transition-opacity hover:opacity-90"
                  >
                    <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                    Start Investigation
                  </Link>
                ) : undefined
              }
            />
          ) : (
            <div className="divide-y divide-[var(--border-subtle)] rounded-md border border-[var(--border-subtle)]">
              {(investigationsQuery.data?.items ?? []).map((inv) => (
                <Link
                  key={inv.id}
                  to={`/projects/${project.id}/investigations/${inv.id}`}
                  className="flex flex-col gap-2 p-3 transition-colors hover:bg-[var(--bg-surface-elevated)]/70 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 space-y-1">
                    <p className="truncate text-sm font-medium text-[var(--text-primary)]">
                      {inv.question}
                    </p>
                    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-[var(--text-muted)]">
                      <span>Scope: {inv.source_scope}</span>
                      <span aria-hidden="true">·</span>
                      <span>{inv.finding_count} findings</span>
                      <span aria-hidden="true">·</span>
                      <span>{inv.evidence_count} evidence</span>
                      <span aria-hidden="true">·</span>
                      <span>{formatDateTime(inv.created_at)}</span>
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-2.5">
                    <span className="font-mono text-xs text-[var(--text-secondary)]">
                      {formatDurationMs(inv.duration_ms, inv.started_at, inv.completed_at)}
                    </span>
                    <InvestigationStatusBadge status={inv.status} />
                  </div>
                </Link>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Personal Scoped MCP Credentials */}
      <ProjectMcpTokensCard orgId={activeOrganization.id} projectId={project.id} />

      {canEdit && (
        <>
          <EditProjectDialog
            orgId={activeOrganization.id}
            project={project}
            open={editOpen}
            onOpenChange={setEditOpen}
          />
          <ConnectRepositoryDialog
            orgId={activeOrganization.id}
            projectId={project.id}
            canManageIntegrations={canDelete}
            open={connectRepoOpen}
            onOpenChange={setConnectRepoOpen}
          />
          <RemoveRepositoryDialog
            orgId={activeOrganization.id}
            projectId={project.id}
            repository={repoToRemove}
            open={Boolean(repoToRemove)}
            onOpenChange={(open) => {
              if (!open) setRepoToRemove(null);
            }}
          />
        </>
      )}

      {canDelete && (
        <DeleteProjectDialog
          orgId={activeOrganization.id}
          project={project}
          open={deleteOpen}
          onOpenChange={setDeleteOpen}
          onDeleted={() => navigate("/projects", { replace: true })}
        />
      )}
    </div>
  );
}
