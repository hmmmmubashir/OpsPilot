import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  AlertCircle,
  Archive,
  ArchiveRestore,
  ArrowLeft,
  BookOpen,
  ExternalLink,
  FolderGit2,
  Lock,
  Pencil,
  Plus,
  RefreshCw,
  SearchCheck,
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
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
import { DeleteProjectDialog } from "@/features/projects/DeleteProjectDialog";
import { EditProjectDialog } from "@/features/projects/EditProjectDialog";
import { ProjectStatusBadge } from "@/features/projects/ProjectStatusBadge";
import { ConnectRepositoryDialog } from "@/features/repositories/ConnectRepositoryDialog";
import { RemoveRepositoryDialog } from "@/features/repositories/RemoveRepositoryDialog";
import { RepositoryStatusBadge } from "@/features/repositories/RepositoryStatusBadge";
import { useActiveOrganization } from "@/hooks/useOrganizations";
import { useProjectDetail, useUpdateProject } from "@/hooks/useProjects";
import { useProjectRepositories } from "@/hooks/useRepositories";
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
  const navigate = useNavigate();

  const {
    activeOrganization,
    isLoading: orgLoading,
  } = useActiveOrganization();

  const orgId = activeOrganization?.id ?? null;
  const projectQuery = useProjectDetail(orgId, projectId);
  const projectReposQuery = useProjectRepositories(orgId, projectId, { limit: 100 });
  const updateMutation = useUpdateProject(orgId ?? "", projectId ?? "");

  const [editOpen, setEditOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [connectRepoOpen, setConnectRepoOpen] = useState(false);
  const [repoToRemove, setRepoToRemove] = useState<Repository | null>(null);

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
              GitHub repositories linked to this project. Repository source indexing arrives in Task
              07.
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
            <ul className="divide-y divide-[var(--border-subtle)] rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
              {linkedRepos.map((repo) => (
                <li
                  key={repo.id}
                  className="flex flex-col justify-between gap-3 px-4 py-3 sm:flex-row sm:items-center"
                >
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
                    </div>
                    <p className="text-[11px] text-[var(--text-muted)]">
                      Owner: {repo.owner_name}
                      {repo.description ? ` · ${repo.description}` : ""}
                    </p>
                  </div>

                  {canEdit && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="self-start text-rose-300 hover:bg-rose-500/10 hover:text-rose-200 sm:self-center"
                      onClick={() => setRepoToRemove(repo)}
                    >
                      <Unlink className="h-3.5 w-3.5" aria-hidden="true" />
                      Disconnect
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      {/* Honest Future Capability Slots */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Documentation Sources</CardTitle>
            <CardDescription>
              Technical specs, runbooks, and architecture docs.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <EmptyState
              icon={BookOpen}
              title="No documentation uploaded yet"
              description="Markdown, PDF, and plaintext knowledge ingestion will attach directly to this project."
            />
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Investigations</CardTitle>
            <CardDescription>
              Evidence-backed AI repository investigations.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <EmptyState
              icon={SearchCheck}
              title="No investigations run yet"
              description="Autonomous diagnostic investigations for this project will appear here once RAG pipelines are enabled."
            />
          </CardContent>
        </Card>
      </div>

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
