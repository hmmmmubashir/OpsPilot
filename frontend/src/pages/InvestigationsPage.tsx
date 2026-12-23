import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { FolderKanban, SearchCode } from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { InvestigationListCard } from "@/features/investigations/InvestigationListCard";
import { NewInvestigationCard } from "@/features/investigations/NewInvestigationCard";
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
import { useProjectInvestigations } from "@/hooks/useInvestigations";
import { useActiveOrganization } from "@/hooks/useOrganizations";
import { useProjects } from "@/hooks/useProjects";
import { useProjectRepositories } from "@/hooks/useRepositories";
import { useInvestigationStore } from "@/stores/useInvestigationStore";
import { ApiClientError } from "@/types/api";
import type { InvestigationStatus } from "@/types/investigation";

const PAGE_SIZE = 10;

export function InvestigationsPage() {
  const { projectId: routeProjectId } = useParams<{ projectId?: string }>();
  const navigate = useNavigate();

  const { activeOrganization, isLoading: orgLoading } = useActiveOrganization();
  const orgId = activeOrganization?.id ?? null;

  const projectsQuery = useProjects(orgId, { status: "active", limit: 100 });
  const projects = projectsQuery.data?.items ?? [];

  const storedProjectId = useInvestigationStore((s) =>
    orgId ? s.selectedProjectByOrg[orgId] : undefined,
  );
  const setStoredProjectId = useInvestigationStore((s) => s.setSelectedProjectId);

  const validStoredProject =
    storedProjectId && projects.some((p) => p.id === storedProjectId) ? storedProjectId : "";
  const validRouteProject =
    routeProjectId && projects.some((p) => p.id === routeProjectId) ? routeProjectId : "";
  const effectiveProjectId = validRouteProject || validStoredProject || projects[0]?.id || "";

  const [statusFilter, setStatusFilter] = useState<InvestigationStatus | undefined>(undefined);
  const [offset, setOffset] = useState(0);

  useEffect(() => {
    if (orgId && routeProjectId && projects.some((p) => p.id === routeProjectId)) {
      setStoredProjectId(orgId, routeProjectId);
    }
  }, [orgId, routeProjectId, projects, setStoredProjectId]);

  useEffect(() => {
    setStatusFilter(undefined);
    setOffset(0);
  }, [orgId, effectiveProjectId]);

  const reposQuery = useProjectRepositories(
    orgId,
    effectiveProjectId || undefined,
    { limit: 100 },
  );
  const investigationsQuery = useProjectInvestigations(orgId, effectiveProjectId || undefined, {
    status: statusFilter,
    limit: PAGE_SIZE,
    offset,
  });

  if (orgLoading || (orgId && projectsQuery.isLoading)) {
    return (
      <div className="space-y-6" aria-label="Loading investigation workspace">
        <Skeleton className="h-10 w-64" />
        <Skeleton className="h-44 w-full rounded-lg" />
        <Skeleton className="h-64 w-full rounded-lg" />
      </div>
    );
  }

  if (!activeOrganization) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Investigations"
          description="Evidence-grounded multi-agent repository investigations."
          badge={<Badge variant="secondary">Workspace</Badge>}
        />
        <NoOrganizationState />
      </div>
    );
  }

  const canStart =
    activeOrganization.role === "owner" ||
    activeOrganization.role === "admin" ||
    activeOrganization.role === "member";

  if (projects.length === 0) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Investigations"
          description="Start evidence-driven repository investigations backed by hybrid retrieval and LangGraph verification."
          badge={<Badge variant="secondary">{activeOrganization.name}</Badge>}
        />
        <EmptyState
          icon={SearchCode}
          title="No active investigations"
          description="Create an active project first, link a GitHub repository or upload technical documentation, and start asking grounded investigation questions."
          action={
            <Button asChild size="sm">
              <Link to="/projects">
                <FolderKanban className="h-4 w-4" aria-hidden="true" />
                Go to Projects
              </Link>
            </Button>
          }
        />
      </div>
    );
  }

  const errorMessage =
    investigationsQuery.error instanceof ApiClientError
      ? investigationsQuery.error.message
      : investigationsQuery.error?.message;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Investigations"
        description="Launch bounded multi-agent investigations across connected repositories, snapshots, and documentation."
        badge={<Badge variant="secondary">{activeOrganization.name}</Badge>}
      />

      <NewInvestigationCard
        orgId={activeOrganization.id}
        projects={projects}
        selectedProjectId={effectiveProjectId}
        onSelectProjectId={
          routeProjectId
            ? (nextProjectId) => {
                setStoredProjectId(activeOrganization.id, nextProjectId);
                navigate(`/projects/${nextProjectId}/investigations`);
              }
            : (nextProjectId) => setStoredProjectId(activeOrganization.id, nextProjectId)
        }
        repositories={reposQuery.data?.items ?? []}
        canStart={canStart}
        onStarted={(created) =>
          navigate(`/projects/${created.project_id}/investigations/${created.id}`)
        }
      />

      <InvestigationListCard
        projectId={effectiveProjectId}
        items={investigationsQuery.data?.items ?? []}
        total={investigationsQuery.data?.total ?? 0}
        limit={PAGE_SIZE}
        offset={offset}
        statusFilter={statusFilter}
        repositories={reposQuery.data?.items ?? []}
        isLoading={investigationsQuery.isLoading}
        isFetching={investigationsQuery.isFetching}
        isError={investigationsQuery.isError}
        errorMessage={errorMessage}
        onStatusFilterChange={(nextStatus) => {
          setStatusFilter(nextStatus);
          setOffset(0);
        }}
        onOffsetChange={setOffset}
        onRefresh={() => investigationsQuery.refetch()}
      />
    </div>
  );
}
