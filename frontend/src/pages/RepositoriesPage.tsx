import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertCircle,
  ExternalLink,
  FolderGit2,
  Lock,
  Plus,
  RefreshCw,
  Search,
  Unlink,
  Unlock,
  X,
} from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
import { ConnectRepositoryDialog } from "@/features/repositories/ConnectRepositoryDialog";
import { RemoveRepositoryDialog } from "@/features/repositories/RemoveRepositoryDialog";
import { RepositoryStatusBadge } from "@/features/repositories/RepositoryStatusBadge";
import { useIntegrations } from "@/hooks/useIntegrations";
import { useActiveOrganization } from "@/hooks/useOrganizations";
import { useProjects } from "@/hooks/useProjects";
import { useOrganizationRepositories } from "@/hooks/useRepositories";
import type { Repository } from "@/types/repository";

const PAGE_SIZE = 12;

export function RepositoriesPage() {
  const {
    activeOrganization,
    isLoading: orgLoading,
    isError: orgIsError,
    error: orgError,
    refetch: refetchOrgs,
  } = useActiveOrganization();

  const activeOrgId = activeOrganization?.id ?? null;

  const [search, setSearch] = useState("");
  const [projectFilter, setProjectFilter] = useState<string>("");
  const [integrationFilter, setIntegrationFilter] = useState<string>("");
  const [offset, setOffset] = useState(0);
  const [connectOpen, setConnectOpen] = useState(false);
  const [repoToRemove, setRepoToRemove] = useState<Repository | null>(null);

  useEffect(() => {
    setSearch("");
    setProjectFilter("");
    setIntegrationFilter("");
    setOffset(0);
    setConnectOpen(false);
    setRepoToRemove(null);
  }, [activeOrgId]);

  const projectsQuery = useProjects(activeOrgId, { limit: 100 });
  const integrationsQuery = useIntegrations(activeOrgId);
  const trimmedSearch = search.trim();
  const reposQuery = useOrganizationRepositories(activeOrgId, {
    project_id: projectFilter || undefined,
    integration_id: integrationFilter || undefined,
    search: trimmedSearch || undefined,
    limit: PAGE_SIZE,
    offset,
  });

  if (orgLoading) {
    return (
      <div className="space-y-6" aria-label="Loading workspace repositories">
        <Skeleton className="h-8 w-52" />
        <Skeleton className="h-64 w-full rounded-lg" />
      </div>
    );
  }

  if (orgIsError) {
    return (
      <Card className="border-rose-500/30">
        <CardContent className="flex items-center justify-between gap-4 p-6">
          <div className="flex items-start gap-3">
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" aria-hidden="true" />
            <div>
              <p className="text-sm font-semibold text-[var(--text-primary)]">
                Unable to load organization workspace
              </p>
              <p className="mt-1 text-xs text-[var(--text-secondary)]">
                {orgError?.message ?? "Unexpected error loading organizations."}
              </p>
            </div>
          </div>
          <Button type="button" variant="outline" size="sm" onClick={() => refetchOrgs()}>
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Retry
          </Button>
        </CardContent>
      </Card>
    );
  }

  if (!activeOrganization) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Repositories"
          description="GitHub repositories linked across your OpsPilot projects."
        />
        <NoOrganizationState />
      </div>
    );
  }

  const canModifyRepos =
    activeOrganization.role === "owner" ||
    activeOrganization.role === "admin" ||
    activeOrganization.role === "member";
  const canManageIntegrations =
    activeOrganization.role === "owner" || activeOrganization.role === "admin";

  const projects = projectsQuery.data?.items ?? [];
  const integrations = integrationsQuery.data ?? [];
  const projectsById = new Map(projects.map((p) => [p.id, p]));
  const integrationsById = new Map(integrations.map((i) => [i.id, i]));

  const items = reposQuery.data?.items ?? [];
  const total = reposQuery.data?.total ?? 0;
  const hasFilters = Boolean(trimmedSearch || projectFilter || integrationFilter);
  const rangeStart = total === 0 ? 0 : offset + 1;
  const rangeEnd = Math.min(offset + items.length, total);
  const hasPrev = offset > 0;
  const hasNext = offset + PAGE_SIZE < total;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Repositories"
        description={`Repositories connected to projects inside ${activeOrganization.name}. Source indexing and code chunking will arrive in Task 07.`}
        badge={
          <Badge variant="info" className="font-mono">
            {activeOrganization.slug}
          </Badge>
        }
        actions={
          canModifyRepos ? (
            <Button type="button" size="sm" onClick={() => setConnectOpen(true)}>
              <Plus className="h-4 w-4" aria-hidden="true" />
              Connect Repository
            </Button>
          ) : (
            <Badge variant="secondary">Read-only ({activeOrganization.role})</Badge>
          )
        }
      />

      {/* Search & Filters */}
      <div className="grid gap-3 md:grid-cols-3">
        <div className="relative">
          <Search
            className="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]"
            aria-hidden="true"
          />
          <Input
            aria-label="Search connected repositories"
            placeholder="Search connected repositories..."
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setOffset(0);
            }}
            className="pl-8 pr-8"
          />
          {search && (
            <button
              type="button"
              aria-label="Clear repository search"
              onClick={() => {
                setSearch("");
                setOffset(0);
              }}
              className="absolute top-1/2 right-2.5 -translate-y-1/2 rounded-sm p-0.5 text-[var(--text-muted)] hover:text-[var(--text-primary)]"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>

        <select
          aria-label="Filter by project"
          value={projectFilter}
          onChange={(event) => {
            setProjectFilter(event.target.value);
            setOffset(0);
          }}
          className="flex h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
        >
          <option value="">All projects</option>
          {projects.map((project) => (
            <option key={project.id} value={project.id}>
              Project: {project.name}
            </option>
          ))}
        </select>

        <select
          aria-label="Filter by GitHub installation"
          value={integrationFilter}
          onChange={(event) => {
            setIntegrationFilter(event.target.value);
            setOffset(0);
          }}
          className="flex h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
        >
          <option value="">All installations</option>
          {integrations.map((integ) => (
            <option key={integ.id} value={integ.id}>
              GitHub: @{integ.external_account_login} (#{integ.installation_id})
            </option>
          ))}
        </select>
      </div>

      {reposQuery.isLoading ? (
        <Skeleton className="h-64 w-full rounded-lg" aria-label="Loading connected repositories" />
      ) : reposQuery.isError ? (
        <div
          role="alert"
          className="flex items-center justify-between gap-4 rounded-lg border border-rose-500/30 bg-rose-500/10 p-5 text-xs text-rose-200"
        >
          <span>Failed to load repositories: {reposQuery.error.message}</span>
          <Button type="button" variant="outline" size="sm" onClick={() => reposQuery.refetch()}>
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Retry
          </Button>
        </div>
      ) : items.length === 0 ? (
        hasFilters ? (
          <EmptyState
            icon={FolderGit2}
            title="No matching connected repositories"
            description="No linked repositories match the active search or filters."
            action={
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  setSearch("");
                  setProjectFilter("");
                  setIntegrationFilter("");
                  setOffset(0);
                }}
              >
                Reset filters
              </Button>
            }
          />
        ) : (
          <EmptyState
            icon={FolderGit2}
            badge="Not Connected"
            title="No repositories connected yet"
            description={
              canModifyRepos
                ? `Connect repositories from an authorized GitHub App installation to associate codebases with projects in ${activeOrganization.name}.`
                : `No repositories have been linked inside ${activeOrganization.name} yet.`
            }
            action={
              canModifyRepos ? (
                <Button type="button" size="sm" onClick={() => setConnectOpen(true)}>
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  Connect Repository
                </Button>
              ) : undefined
            }
          />
        )
      ) : (
        <Card>
          <CardHeader className="flex flex-row items-center justify-between gap-3">
            <div>
              <CardTitle>Connected Repositories</CardTitle>
              <CardDescription>
                Showing {rangeStart}–{rangeEnd} of {total}{" "}
                {total === 1 ? "repository" : "repositories"} across {activeOrganization.name}.
              </CardDescription>
            </div>
            <Badge variant="secondary" className="font-mono">
              {total} total
            </Badge>
          </CardHeader>
          <CardContent className="p-0">
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Repository</TableHead>
                  <TableHead>Project</TableHead>
                  <TableHead>Installation</TableHead>
                  <TableHead>Branch</TableHead>
                  <TableHead>Visibility</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Last Synced</TableHead>
                  {canModifyRepos && <TableHead className="text-right">Actions</TableHead>}
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((repo) => {
                  const project = projectsById.get(repo.project_id);
                  const integration = repo.integration_id
                    ? integrationsById.get(repo.integration_id)
                    : undefined;

                  return (
                    <TableRow key={repo.id}>
                      <TableCell>
                        <div className="flex items-center gap-2">
                          <a
                            href={repo.html_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1.5 font-mono text-xs font-medium text-[var(--text-primary)] hover:text-sky-300"
                          >
                            {repo.full_name}
                            <ExternalLink className="h-3 w-3 text-[var(--text-muted)]" />
                          </a>
                        </div>
                        <p className="text-[11px] text-[var(--text-muted)]">
                          Owner: {repo.owner_name}
                        </p>
                      </TableCell>
                      <TableCell className="text-xs">
                        {project ? (
                          <Link
                            to={`/projects/${project.id}`}
                            className="font-medium text-sky-400 hover:text-sky-300"
                          >
                            {project.name}
                          </Link>
                        ) : (
                          <span className="font-mono text-[var(--text-muted)]">
                            {repo.project_id.slice(0, 8)}
                          </span>
                        )}
                      </TableCell>
                      <TableCell className="text-xs">
                        {integration ? (
                          <span className="font-mono text-[var(--text-secondary)]">
                            @{integration.external_account_login}
                          </span>
                        ) : (
                          <span className="text-[var(--text-muted)]">Disconnected</span>
                        )}
                      </TableCell>
                      <TableCell className="font-mono text-xs">{repo.default_branch}</TableCell>
                      <TableCell>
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
                      </TableCell>
                      <TableCell>
                        <RepositoryStatusBadge status={repo.index_status} />
                      </TableCell>
                      <TableCell className="text-xs text-[var(--text-muted)]">
                        {repo.last_synced_at
                          ? new Date(repo.last_synced_at).toLocaleDateString()
                          : "Not synced"}
                      </TableCell>
                      {canModifyRepos && (
                        <TableCell className="text-right">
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
                        </TableCell>
                      )}
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>

            <div className="flex flex-col items-center justify-between gap-3 border-t border-[var(--border-subtle)] px-4 py-3 text-xs text-[var(--text-secondary)] sm:flex-row">
              <span>
                Showing {rangeStart}–{rangeEnd} of {total}
              </span>
              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={!hasPrev || reposQuery.isFetching}
                  onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                >
                  Previous
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={!hasNext || reposQuery.isFetching}
                  onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                >
                  Next
                </Button>
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      <ConnectRepositoryDialog
        orgId={activeOrganization.id}
        canManageIntegrations={canManageIntegrations}
        open={connectOpen}
        onOpenChange={setConnectOpen}
      />

      <RemoveRepositoryDialog
        orgId={activeOrganization.id}
        projectId={repoToRemove?.project_id ?? ""}
        repository={repoToRemove}
        open={Boolean(repoToRemove)}
        onOpenChange={(open) => {
          if (!open) setRepoToRemove(null);
        }}
      />
    </div>
  );
}
