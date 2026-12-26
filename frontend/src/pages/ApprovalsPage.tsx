import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AlertTriangle, CheckSquare, Plus, RefreshCw, ShieldAlert } from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { CreateProposalDialog } from "@/features/approvals/CreateProposalDialog";
import { ProposalDetailPanel } from "@/features/approvals/ProposalDetailPanel";
import {
  ExecutionStatusBadge,
  ProposalActionBadge,
  ProposalStatusBadge,
} from "@/features/approvals/ProposalStatusBadge";
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
import { useOrganizationProposals } from "@/hooks/useApprovals";
import { useCurrentUser } from "@/hooks/useAuth";
import { useProjectInvestigations } from "@/hooks/useInvestigations";
import { useActiveOrganization } from "@/hooks/useOrganizations";
import { useProjects } from "@/hooks/useProjects";
import { cn } from "@/lib/utils";
import type { ProposalStatus } from "@/types/approval";

const PAGE_SIZE = 12;

const STATUS_FILTERS: Array<{ label: string; value: ProposalStatus | undefined }> = [
  { label: "All", value: undefined },
  { label: "Pending Approval", value: "PENDING_APPROVAL" },
  { label: "Draft", value: "DRAFT" },
  { label: "Approved", value: "APPROVED" },
  { label: "Rejected", value: "REJECTED" },
  { label: "Expired", value: "EXPIRED" },
  { label: "Stale", value: "STALE" },
  { label: "Cancelled", value: "CANCELLED" },
];

export function ApprovalsPage() {
  const { activeOrganization, isLoading: orgLoading } = useActiveOrganization();
  const currentUserQuery = useCurrentUser();
  const orgId = activeOrganization?.id ?? null;

  const [searchParams, setSearchParams] = useSearchParams();
  const urlCreate = searchParams.get("create") === "1" || searchParams.get("create") === "true";
  const urlProjectId = searchParams.get("projectId") ?? "";
  const urlInvestigationId = searchParams.get("investigationId") ?? "";
  const urlFindingId = searchParams.get("findingId") ?? "";
  const urlProposalId = searchParams.get("proposalId") ?? "";

  const [statusFilter, setStatusFilter] = useState<ProposalStatus | undefined>(undefined);
  const [projectFilter, setProjectFilter] = useState<string>(urlProjectId);
  const [investigationFilter, setInvestigationFilter] = useState<string>(urlInvestigationId);
  const [offset, setOffset] = useState(0);
  const [selectedProposal, setSelectedProposal] = useState<{
    id: string;
    projectId: string;
  } | null>(null);
  const [createOpen, setCreateOpen] = useState(false);

  const prevOrgRef = useRef<string | null>(null);
  const handledUrlCreateRef = useRef<string | null>(null);

  const projectsQuery = useProjects(orgId, { status: "active", limit: 100 });
  const projects = projectsQuery.data?.items ?? [];
  const projectInvestigationsQuery = useProjectInvestigations(
    orgId,
    projectFilter || undefined,
    { limit: 100 },
  );

  const canCreateProposal =
    activeOrganization?.role === "owner" ||
    activeOrganization?.role === "admin" ||
    activeOrganization?.role === "member";

  const validProjectFilter =
    !projectFilter || projectsQuery.isLoading || projects.some((p) => p.id === projectFilter);
  const queryProjectId = projectFilter && validProjectFilter ? projectFilter : undefined;

  const proposalsQuery = useOrganizationProposals(orgId, {
    project_id: queryProjectId,
    source_investigation_id: investigationFilter || undefined,
    status: statusFilter,
    limit: PAGE_SIZE,
    offset,
  });

  // Reset filters & stale URL context ONLY when switching from one org to another
  useEffect(() => {
    if (!orgId) {
      prevOrgRef.current = null;
      return;
    }
    if (prevOrgRef.current !== null && prevOrgRef.current !== orgId) {
      setStatusFilter(undefined);
      setProjectFilter("");
      setInvestigationFilter("");
      setOffset(0);
      setSelectedProposal(null);
      setCreateOpen(false);
      handledUrlCreateRef.current = null;
      if (searchParams.toString()) {
        setSearchParams({}, { replace: true });
      }
    }
    prevOrgRef.current = orgId;
  }, [orgId, searchParams, setSearchParams]);

  // Open CreateProposalDialog automatically on ?create=1 when authorized
  useEffect(() => {
    if (!orgId || orgLoading || projectsQuery.isLoading) return;
    if (!urlCreate) {
      handledUrlCreateRef.current = null;
      return;
    }
    const signature = `${orgId}:${urlProjectId}:${urlInvestigationId}:${urlFindingId}`;
    if (handledUrlCreateRef.current === signature) return;
    handledUrlCreateRef.current = signature;

    if (canCreateProposal && projects.length > 0) {
      setCreateOpen(true);
    }
  }, [
    orgId,
    orgLoading,
    projectsQuery.isLoading,
    projects.length,
    canCreateProposal,
    urlCreate,
    urlProjectId,
    urlInvestigationId,
    urlFindingId,
  ]);

  const proposals = proposalsQuery.data?.items ?? [];
  const total = proposalsQuery.data?.total ?? 0;

  // Build available investigation filter options from project investigations + loaded proposals
  const investigationOptions = useMemo(() => {
    const map = new Map<string, string>();
    for (const inv of projectInvestigationsQuery.data?.items ?? []) {
      if (inv.status === "completed" || inv.status === "partial" || inv.id === investigationFilter) {
        map.set(inv.id, inv.question);
      }
    }
    for (const p of proposals) {
      if (p.source_investigation_id && !map.has(p.source_investigation_id)) {
        map.set(
          p.source_investigation_id,
          p.source_investigation_question ?? `Investigation ${p.source_investigation_id.slice(0, 8)}`,
        );
      }
    }
    if (investigationFilter && !map.has(investigationFilter)) {
      map.set(investigationFilter, `Investigation ${investigationFilter.slice(0, 8)}`);
    }
    return Array.from(map.entries()).map(([id, question]) => ({ id, question }));
  }, [projectInvestigationsQuery.data, proposals, investigationFilter]);

  useEffect(() => {
    if (proposals.length === 0) {
      setSelectedProposal(null);
      return;
    }
    if (urlProposalId) {
      const requested = proposals.find((p) => p.id === urlProposalId);
      if (requested && selectedProposal?.id !== requested.id) {
        setSelectedProposal({ id: requested.id, projectId: requested.project_id });
        return;
      }
    }
    if (!selectedProposal || !proposals.some((p) => p.id === selectedProposal.id)) {
      setSelectedProposal({ id: proposals[0].id, projectId: proposals[0].project_id });
    }
  }, [proposals, selectedProposal, urlProposalId]);

  if (orgLoading || currentUserQuery.isLoading) {
    return (
      <div className="space-y-6" aria-label="Loading approvals workspace">
        <Skeleton className="h-10 w-64" />
        <Skeleton className="h-28 w-full rounded-lg" />
        <Skeleton className="h-64 w-full rounded-lg" />
      </div>
    );
  }

  if (!activeOrganization) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Approvals"
          description="Review and explicitly authorize proposed external write actions before execution."
          badge={<Badge variant="warning">Human Gate Required</Badge>}
        />
        <NoOrganizationState />
      </div>
    );
  }

  const currentUserId = currentUserQuery.data?.id ?? "";
  const invalidProjectUrlWarning =
    Boolean(projectFilter) && !projectsQuery.isLoading && !projects.some((p) => p.id === projectFilter);
  const viewerUrlCreateWarning = Boolean(urlCreate && !canCreateProposal);

  const handleClearCreateParams = (nextOpen: boolean) => {
    setCreateOpen(nextOpen);
    if (!nextOpen && urlCreate) {
      const next = new URLSearchParams(searchParams);
      next.delete("create");
      next.delete("findingId");
      setSearchParams(next, { replace: true });
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title="Approvals"
        description="Review and explicitly authorize proposed repository modifications before any future execution."
        badge={<Badge variant="warning">Human Gate Required</Badge>}
        actions={
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => void proposalsQuery.refetch()}
              disabled={proposalsQuery.isFetching}
            >
              <RefreshCw
                className={cn("h-3.5 w-3.5", proposalsQuery.isFetching && "animate-spin")}
                aria-hidden="true"
              />
              Refresh
            </Button>
            {canCreateProposal && projects.length > 0 && (
              <Button type="button" size="sm" onClick={() => setCreateOpen(true)}>
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                New Proposal
              </Button>
            )}
          </div>
        }
      />

      <Card>
        <CardHeader className="flex flex-row items-start gap-3 space-y-0">
          <div className="mt-0.5 rounded-md border border-amber-500/25 bg-amber-500/10 p-2 text-amber-300">
            <ShieldAlert className="h-4 w-4" aria-hidden="true" />
          </div>
          <div className="space-y-1">
            <CardTitle>Mandatory Human-in-the-Loop Policy</CardTitle>
            <CardDescription>
              Autonomous agents may read indexed repositories, search documentation, and propose
              modifications. Every action proposal binds to a deterministic SHA-256 payload hash
              and enforces separation of duties before any future execution.
            </CardDescription>
          </div>
        </CardHeader>
      </Card>

      {(invalidProjectUrlWarning || viewerUrlCreateWarning) && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
        >
          <span className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
            {viewerUrlCreateWarning
              ? `Your current role (${activeOrganization.role}) is read-only and cannot create action proposals.`
              : "The project referenced in the URL was not found or is inaccessible in this organization."}
          </span>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={() => {
              setProjectFilter("");
              setInvestigationFilter("");
              setSearchParams({}, { replace: true });
            }}
          >
            Clear URL filters
          </Button>
        </div>
      )}

      {/* Filter Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          className="flex flex-wrap items-center gap-1.5"
          role="group"
          aria-label="Proposal status filters"
        >
          {STATUS_FILTERS.map((filter) => {
            const active = statusFilter === filter.value;
            return (
              <button
                key={filter.label}
                type="button"
                onClick={() => {
                  setStatusFilter(filter.value);
                  setOffset(0);
                }}
                className={cn(
                  "rounded-md border px-2.5 py-1 text-xs font-medium transition-colors",
                  active
                    ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                    : "border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
                )}
              >
                {filter.label}
              </button>
            );
          })}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {projects.length > 0 && (
            <select
              aria-label="Filter proposals by project"
              value={validProjectFilter ? projectFilter : ""}
              onChange={(e) => {
                setProjectFilter(e.target.value);
                setInvestigationFilter("");
                setOffset(0);
              }}
              className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs text-[var(--text-primary)]"
            >
              <option value="">All Projects</option>
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          )}

          {(investigationOptions.length > 0 || investigationFilter) && (
            <select
              aria-label="Filter proposals by investigation"
              value={investigationFilter}
              onChange={(e) => {
                setInvestigationFilter(e.target.value);
                setOffset(0);
              }}
              className="h-8 max-w-xs rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs text-[var(--text-primary)]"
            >
              <option value="">All Provenance (Investigations & Standalone)</option>
              {investigationOptions.map((inv) => (
                <option key={inv.id} value={inv.id}>
                  Inv: {inv.question.slice(0, 64)}
                </option>
              ))}
            </select>
          )}
        </div>
      </div>

      {/* Content states */}
      {proposalsQuery.isLoading ? (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          <Skeleton className="h-72 lg:col-span-5" />
          <Skeleton className="h-96 lg:col-span-7" />
        </div>
      ) : proposalsQuery.isError ? (
        <Card>
          <CardContent className="py-8 text-center">
            <p className="text-sm text-rose-300">
              {proposalsQuery.error?.message ?? "Failed to load approval proposals."}
            </p>
            <Button
              variant="secondary"
              size="sm"
              className="mt-3"
              onClick={() => void proposalsQuery.refetch()}
            >
              Retry
            </Button>
          </CardContent>
        </Card>
      ) : proposals.length === 0 ? (
        <EmptyState
          icon={CheckSquare}
          title="No pending approval requests"
          description="When an investigation or team member prepares a repository modification proposal, the exact file operations, payload SHA-256 hash, and supporting evidence will appear here for review."
        />
      ) : (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          {/* Proposal Queue */}
          <Card className="lg:col-span-5">
            <CardHeader>
              <CardTitle className="text-sm">Proposal Queue ({total})</CardTitle>
              <CardDescription>
                Select a proposal to inspect its diffs, investigation provenance, and audit log.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-2.5">
              {proposals.map((item) => {
                const isSelected = selectedProposal?.id === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() =>
                      setSelectedProposal({ id: item.id, projectId: item.project_id })
                    }
                    className={cn(
                      "w-full rounded-md border p-3 text-left transition-colors",
                      isSelected
                        ? "border-sky-500/40 bg-sky-500/10"
                        : "border-[var(--border-subtle)] bg-[var(--bg-canvas)] hover:border-[var(--border-strong)]",
                    )}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <ProposalStatusBadge status={item.status} />
                        {item.execution_status !== "NOT_EXECUTED" && (
                          <ExecutionStatusBadge status={item.execution_status} />
                        )}
                        {item.source_investigation_id ? (
                          <Badge variant="info">Linked Investigation</Badge>
                        ) : (
                          <Badge variant="secondary">Standalone</Badge>
                        )}
                      </div>
                      <ProposalActionBadge actionType={item.action_type} />
                    </div>
                    <p className="mt-2 truncate text-sm font-medium text-[var(--text-primary)]">
                      {item.title}
                    </p>
                    {item.source_investigation_question && (
                      <p className="mt-0.5 truncate text-[11px] text-sky-300/90">
                        Inv: {item.source_investigation_question}
                        {(item.linked_findings_count ?? 0) > 0
                          ? ` · ${item.linked_findings_count} finding(s)`
                          : ""}
                      </p>
                    )}
                    <p className="mt-0.5 truncate font-mono text-[11px] text-[var(--text-muted)]">
                      {item.repository_full_name ?? item.repository_id}
                    </p>
                    <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--text-secondary)]">
                      <span>{item.requester_email ?? "Requester"}</span>
                      <span>
                        {item.expires_at
                          ? `Exp ${new Date(item.expires_at).toLocaleDateString()}`
                          : new Date(item.created_at).toLocaleDateString()}
                      </span>
                    </div>
                  </button>
                );
              })}

              {total > PAGE_SIZE && (
                <div className="flex items-center justify-between pt-2 text-xs">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={offset === 0}
                    onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                  >
                    Previous
                  </Button>
                  <span className="text-[var(--text-muted)]">
                    {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}
                  </span>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={offset + PAGE_SIZE >= total}
                    onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                  >
                    Next
                  </Button>
                </div>
              )}
            </CardContent>
          </Card>

          {/* Proposal Inspector */}
          <div className="lg:col-span-7">
            {selectedProposal && orgId && (
              <ProposalDetailPanel
                orgId={orgId}
                projectId={selectedProposal.projectId}
                proposalId={selectedProposal.id}
                userRole={activeOrganization.role}
                currentUserId={currentUserId}
              />
            )}
          </div>
        </div>
      )}

      {orgId && projects.length > 0 && canCreateProposal && (
        <CreateProposalDialog
          open={createOpen}
          onOpenChange={handleClearCreateParams}
          orgId={orgId}
          projects={projects}
          initialProjectId={urlProjectId || projectFilter || projects[0].id}
          initialInvestigationId={urlCreate ? urlInvestigationId : undefined}
          initialFindingId={urlCreate ? urlFindingId : undefined}
          onCreated={(created) => {
            setSelectedProposal({ id: created.id, projectId: created.project_id });
          }}
        />
      )}
    </div>
  );
}
