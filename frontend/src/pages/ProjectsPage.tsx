import { useEffect, useState } from "react";
import { AlertCircle, FolderKanban, Plus, RefreshCw } from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
import { CreateProjectDialog } from "@/features/projects/CreateProjectDialog";
import { ProjectCard } from "@/features/projects/ProjectCard";
import { ProjectFilters, type ProjectStatusFilter } from "@/features/projects/ProjectFilters";
import { useActiveOrganization } from "@/hooks/useOrganizations";
import { useProjects } from "@/hooks/useProjects";

const PAGE_SIZE = 12;

export function ProjectsPage() {
  const {
    activeOrganization,
    isLoading: orgLoading,
    isError: orgIsError,
    error: orgError,
    refetch: refetchOrgs,
  } = useActiveOrganization();

  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<ProjectStatusFilter>("all");
  const [offset, setOffset] = useState(0);
  const [createOpen, setCreateOpen] = useState(false);

  const activeOrgId = activeOrganization?.id ?? null;

  useEffect(() => {
    setOffset(0);
    setSearch("");
    setStatusFilter("all");
  }, [activeOrgId]);

  const trimmedSearch = search.trim();
  const projectsQuery = useProjects(activeOrgId, {
    status: statusFilter === "all" ? undefined : statusFilter,
    search: trimmedSearch || undefined,
    limit: PAGE_SIZE,
    offset,
  });

  if (orgLoading) {
    return (
      <div className="space-y-6" aria-label="Loading organization workspace">
        <div className="space-y-2">
          <Skeleton className="h-4 w-32" />
          <Skeleton className="h-7 w-48" />
        </div>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {Array.from({ length: 3 }).map((_, idx) => (
            <Skeleton key={idx} className="h-44 w-full rounded-lg" />
          ))}
        </div>
      </div>
    );
  }

  if (orgIsError) {
    return (
      <Card className="border-rose-500/30">
        <CardContent className="flex flex-col items-start justify-between gap-4 p-6 sm:flex-row sm:items-center">
          <div className="flex items-start gap-3">
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" aria-hidden="true" />
            <div>
              <p className="text-sm font-semibold text-[var(--text-primary)]">
                Unable to load organizations
              </p>
              <p className="mt-1 text-xs text-[var(--text-secondary)]">
                {orgError?.message ?? "An unexpected error occurred."}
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
          title="Projects"
          description="Organization-scoped software repositories, documentation sets, and investigation workspaces."
        />
        <NoOrganizationState />
      </div>
    );
  }

  const canCreateProject =
    activeOrganization.role === "owner" ||
    activeOrganization.role === "admin" ||
    activeOrganization.role === "member";

  const items = projectsQuery.data?.items ?? [];
  const total = projectsQuery.data?.total ?? 0;
  const hasFilters = Boolean(trimmedSearch) || statusFilter !== "all";
  const rangeStart = total === 0 ? 0 : offset + 1;
  const rangeEnd = Math.min(offset + items.length, total);
  const hasPrev = offset > 0;
  const hasNext = offset + PAGE_SIZE < total;

  function handleSearchChange(value: string) {
    setSearch(value);
    setOffset(0);
  }

  function handleStatusChange(value: ProjectStatusFilter) {
    setStatusFilter(value);
    setOffset(0);
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Projects"
        description={`Manage projects inside ${activeOrganization.name}. Each project isolates future repositories, uploaded docs, and AI investigations.`}
        badge={
          <Badge variant="info" className="font-mono">
            {activeOrganization.slug}
          </Badge>
        }
        actions={
          canCreateProject ? (
            <Button type="button" size="sm" onClick={() => setCreateOpen(true)}>
              <Plus className="h-4 w-4" aria-hidden="true" />
              New Project
            </Button>
          ) : (
            <Badge variant="secondary">Read-only ({activeOrganization.role})</Badge>
          )
        }
      />

      <ProjectFilters
        search={search}
        onSearchChange={handleSearchChange}
        status={statusFilter}
        onStatusChange={handleStatusChange}
      />

      {projectsQuery.isLoading ? (
        <div
          aria-label="Loading projects"
          className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3"
        >
          {Array.from({ length: 6 }).map((_, idx) => (
            <Skeleton key={idx} className="h-44 w-full rounded-lg" />
          ))}
        </div>
      ) : projectsQuery.isError ? (
        <div
          role="alert"
          className="flex flex-col items-start justify-between gap-4 rounded-lg border border-rose-500/30 bg-rose-500/10 p-5 sm:flex-row sm:items-center"
        >
          <div className="flex items-start gap-3">
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" aria-hidden="true" />
            <div>
              <p className="text-sm font-medium text-rose-100">Failed to load projects</p>
              <p className="mt-0.5 text-xs text-rose-200/80">
                {projectsQuery.error.message}
              </p>
            </div>
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => projectsQuery.refetch()}
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Retry
          </Button>
        </div>
      ) : items.length === 0 ? (
        hasFilters ? (
          <EmptyState
            icon={FolderKanban}
            title="No matching projects"
            description="No projects matched your current search or status filter in this organization."
            action={
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  setSearch("");
                  setStatusFilter("all");
                  setOffset(0);
                }}
              >
                Reset filters
              </Button>
            }
          />
        ) : (
          <EmptyState
            icon={FolderKanban}
            title="No projects in this organization yet"
            description={
              canCreateProject
                ? `Create the first project in ${activeOrganization.name} to establish a tenant-scoped workspace.`
                : `No projects have been created in ${activeOrganization.name} yet. Members, admins, or owners can create projects.`
            }
            action={
              canCreateProject ? (
                <Button type="button" size="sm" onClick={() => setCreateOpen(true)}>
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  Create project
                </Button>
              ) : undefined
            }
          />
        )
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {items.map((project) => (
              <ProjectCard key={project.id} project={project} />
            ))}
          </div>

          <div className="flex flex-col items-center justify-between gap-3 border-t border-[var(--border-subtle)] pt-4 text-xs text-[var(--text-secondary)] sm:flex-row">
            <span>
              Showing {rangeStart}–{rangeEnd} of {total}{" "}
              {total === 1 ? "project" : "projects"}
            </span>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={!hasPrev || projectsQuery.isFetching}
                onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
              >
                Previous
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={!hasNext || projectsQuery.isFetching}
                onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
              >
                Next
              </Button>
            </div>
          </div>
        </>
      )}

      <CreateProjectDialog
        orgId={activeOrganization.id}
        open={createOpen}
        onOpenChange={setCreateOpen}
      />
    </div>
  );
}
