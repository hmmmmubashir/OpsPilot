import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  Clock,
  ExternalLink,
  GitBranch,
  GitCommit,
  GitPullRequest,
  History,
  Loader2,
  Plus,
} from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { CreateProposalDialog } from "@/features/approvals/CreateProposalDialog";
import {
  ExecutionStatusBadge,
  ProposalActionBadge,
  ProposalStatusBadge,
} from "@/features/approvals/ProposalStatusBadge";
import { formatDateTime, shortSha } from "@/features/ingestion/formatters";
import { EvidenceExplorer } from "@/features/investigations/EvidenceExplorer";
import { FailureRetryBanner } from "@/features/investigations/FailureRetryBanner";
import { formatDurationMs, formatStageLabel } from "@/features/investigations/formatters";
import { InvestigationReportView } from "@/features/investigations/InvestigationReportView";
import { InvestigationStatusBadge } from "@/features/investigations/InvestigationStatusBadge";
import { InvestigationTimeline } from "@/features/investigations/InvestigationTimeline";
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
import {
  useProjectProposals,
  useProposalExecutionsForList,
} from "@/hooks/useApprovals";
import {
  useInvestigationDetail,
  useInvestigationReport,
  useInvestigationSteps,
  useRetryInvestigation,
} from "@/hooks/useInvestigations";
import { useInvestigationStream } from "@/hooks/useInvestigationStream";
import { useActiveOrganization } from "@/hooks/useOrganizations";
import { useProjectDetail } from "@/hooks/useProjects";
import { useProjectRepositories } from "@/hooks/useRepositories";
import { ApiClientError } from "@/types/api";
import type { ActionProposalDetail } from "@/types/approval";
import { isActiveInvestigationStatus, type InvestigationFinding } from "@/types/investigation";

export function InvestigationDetailPage() {
  const { projectId, investigationId } = useParams<{
    projectId: string;
    investigationId: string;
  }>();

  const { activeOrganization, isLoading: orgLoading } = useActiveOrganization();
  const orgId = activeOrganization?.id ?? null;

  const [pollFallback, setPollFallback] = useState(false);
  const [activeEvidenceRef, setActiveEvidenceRef] = useState<string | null>(null);
  const [proposalDialogOpen, setProposalDialogOpen] = useState(false);
  const [proposalFinding, setProposalFinding] = useState<InvestigationFinding | null>(null);
  const [createdProposal, setCreatedProposal] = useState<ActionProposalDetail | null>(null);

  const projectQuery = useProjectDetail(orgId, projectId);
  const reposQuery = useProjectRepositories(orgId, projectId, { limit: 100 });
  const detailQuery = useInvestigationDetail(orgId, projectId, investigationId, pollFallback);
  const stepsQuery = useInvestigationSteps(orgId, projectId, investigationId, pollFallback);
  const linkedProposalsQuery = useProjectProposals(
    orgId,
    projectId,
    { source_investigation_id: investigationId, limit: 20 },
    Boolean(orgId && projectId && investigationId),
  );
  const linkedProposals = linkedProposalsQuery.data?.items ?? [];
  const executionByProposalId = useProposalExecutionsForList(orgId, projectId, linkedProposals);

  const investigation = detailQuery.data;

  const stream = useInvestigationStream({
    orgId,
    projectId,
    investigationId,
    status: investigation?.status,
    persistedEvents: stepsQuery.data?.events,
  });

  useEffect(() => {
    setPollFallback(stream.usePollingFallback);
  }, [stream.usePollingFallback]);

  useEffect(() => {
    setActiveEvidenceRef(null);
    setProposalDialogOpen(false);
    setProposalFinding(null);
    setCreatedProposal(null);
  }, [orgId, projectId, investigationId]);

  const reportReady =
    investigation?.status === "completed" || investigation?.status === "partial";
  const reportQuery = useInvestigationReport(
    orgId,
    projectId,
    investigationId,
    Boolean(reportReady),
  );
  const retryMutation = useRetryInvestigation(
    orgId ?? "",
    projectId ?? "",
    investigationId ?? "",
  );

  if (orgLoading || (orgId && detailQuery.isLoading)) {
    return (
      <div className="space-y-6" aria-label="Loading investigation details">
        <Skeleton className="h-5 w-40" />
        <Skeleton className="h-24 w-full rounded-lg" />
        <Skeleton className="h-64 w-full rounded-lg" />
      </div>
    );
  }

  if (!activeOrganization) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Investigation Detail"
          description="Select an organization workspace to inspect investigations."
        />
        <NoOrganizationState />
      </div>
    );
  }

  if (detailQuery.isError) {
    const httpStatus =
      detailQuery.error instanceof ApiClientError ? detailQuery.error.status : undefined;
    const isNotFound = httpStatus === 404;

    return (
      <div className="space-y-6">
        <Link
          to={projectId ? `/projects/${projectId}/investigations` : "/investigations"}
          className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to investigations
        </Link>

        <Card className="border-rose-500/30">
          <CardContent className="flex items-start gap-3 p-6">
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" aria-hidden="true" />
            <div>
              <p className="text-sm font-semibold text-[var(--text-primary)]">
                {isNotFound ? "Investigation not found" : "Unable to load investigation"}
              </p>
              <p className="mt-1 text-xs text-[var(--text-secondary)]">
                {isNotFound
                  ? "This investigation does not exist in the selected organization or project."
                  : detailQuery.error.message}
              </p>
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  if (!investigation) {
    return null;
  }

  const repositories = reposQuery.data?.items ?? [];
  const linkedRepo = investigation.repository_id
    ? repositories.find((r) => r.id === investigation.repository_id)
    : undefined;

  const canCreateProposal =
    activeOrganization.role === "owner" ||
    activeOrganization.role === "admin" ||
    activeOrganization.role === "member";
  const canRetry = canCreateProposal;

  const evidenceItems = reportQuery.data?.evidence ?? [];
  const isActive = isActiveInvestigationStatus(investigation.status);

  const openProposalFlow = (finding: InvestigationFinding | null) => {
    setProposalFinding(finding);
    setProposalDialogOpen(true);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Link
          to={`/projects/${investigation.project_id}/investigations`}
          className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to {projectQuery.data?.name ? `${projectQuery.data.name} ` : ""}Investigations
        </Link>
        {projectQuery.data && (
          <Button asChild size="sm" variant="ghost">
            <Link to={`/projects/${investigation.project_id}`}>Project Overview</Link>
          </Button>
        )}
      </div>

      <PageHeader
        title={investigation.question}
        description={`Scoped to ${linkedRepo ? linkedRepo.full_name : "all project repositories & documentation"} (${investigation.source_scope}).`}
        badge={<InvestigationStatusBadge status={investigation.status} />}
        actions={
          canCreateProposal && reportReady ? (
            <Button type="button" size="sm" onClick={() => openProposalFlow(null)}>
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              Create Action Proposal
            </Button>
          ) : undefined
        }
      />

      {/* Execution Summary Strip */}
      <Card>
        <CardContent className="grid gap-4 p-4 sm:grid-cols-2 lg:grid-cols-5">
          <div className="space-y-1">
            <p className="text-[11px] uppercase tracking-wide text-[var(--text-muted)]">
              Repository Scope
            </p>
            <p className="flex items-center gap-1.5 text-xs font-medium text-[var(--text-primary)]">
              <GitBranch className="h-3.5 w-3.5 text-[var(--text-muted)]" aria-hidden="true" />
              {linkedRepo ? linkedRepo.full_name : "All Project Sources"}
            </p>
          </div>

          <div className="space-y-1">
            <p className="text-[11px] uppercase tracking-wide text-[var(--text-muted)]">
              Snapshot & Commit
            </p>
            <p className="flex items-center gap-1.5 font-mono text-xs font-medium text-[var(--text-primary)]">
              <GitCommit className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
              {investigation.resolved_commit_sha
                ? shortSha(investigation.resolved_commit_sha)
                : investigation.snapshot_id
                  ? `Pinned (${investigation.snapshot_id.slice(0, 8)})`
                  : "Current COMPLETE"}
            </p>
            {(investigation.snapshot_id || investigation.resolved_snapshot_id) && (
              <Badge variant={investigation.snapshot_id ? "info" : "secondary"}>
                <History className="h-3 w-3" aria-hidden="true" />
                {investigation.snapshot_id ? "Historical Snapshot" : "Latest Snapshot"}
              </Badge>
            )}
          </div>

          <div className="space-y-1">
            <p className="text-[11px] uppercase tracking-wide text-[var(--text-muted)]">
              Current Stage
            </p>
            <p className="text-xs font-medium text-[var(--text-primary)]">
              {formatStageLabel(investigation.current_stage)}
            </p>
            <p className="text-[11px] text-[var(--text-muted)]">
              Attempt {investigation.attempt_count}/{investigation.max_attempts}
            </p>
          </div>

          <div className="space-y-1">
            <p className="text-[11px] uppercase tracking-wide text-[var(--text-muted)]">
              Timestamps
            </p>
            <p className="text-xs text-[var(--text-secondary)]">
              Created {formatDateTime(investigation.created_at)}
            </p>
            <p className="text-[11px] text-[var(--text-muted)]">
              {investigation.completed_at
                ? `Completed ${formatDateTime(investigation.completed_at)}`
                : isActive
                  ? "Execution in progress..."
                  : "Not completed"}
            </p>
          </div>

          <div className="space-y-1">
            <p className="text-[11px] uppercase tracking-wide text-[var(--text-muted)]">
              Duration & Output
            </p>
            <p className="flex items-center gap-1.5 font-mono text-xs font-medium text-[var(--text-primary)]">
              <Clock className="h-3.5 w-3.5 text-[var(--text-muted)]" aria-hidden="true" />
              {formatDurationMs(
                investigation.duration_ms,
                investigation.started_at,
                investigation.completed_at,
              )}
            </p>
            <p className="text-[11px] text-[var(--text-muted)]">
              {investigation.evidence_count} evidence · {investigation.supported_finding_count}/
              {investigation.finding_count} supported
            </p>
          </div>
        </CardContent>
      </Card>

      <FailureRetryBanner
        investigation={investigation}
        canRetry={canRetry}
        isRetrying={retryMutation.isPending}
        retryError={retryMutation.error}
        onRetry={() => retryMutation.mutate()}
      />

      <InvestigationTimeline
        investigationStatus={investigation.status}
        steps={stepsQuery.data?.steps ?? reportQuery.data?.agent_steps ?? []}
        events={stream.events}
        connectionMode={stream.connectionMode}
      />

      {isActive && (
        <Card className="border-sky-500/25 bg-sky-500/[0.03]">
          <CardContent className="flex items-center gap-3 p-5 text-xs text-[var(--text-secondary)]">
            <Loader2 className="h-4 w-4 animate-spin text-sky-400" aria-hidden="true" />
            <span>
              Multi-agent investigation is running. Verified findings, citations, and retrieved
              snippets will appear here once verification and report composition finish.
            </span>
          </CardContent>
        </Card>
      )}

      {reportReady && reportQuery.isLoading && (
        <div className="grid gap-6 lg:grid-cols-3" aria-label="Loading investigation report">
          <Skeleton className="h-72 rounded-lg lg:col-span-2" />
          <Skeleton className="h-72 rounded-lg" />
        </div>
      )}

      {reportReady && reportQuery.isError && (
        <Card className="border-rose-500/30">
          <CardContent className="flex items-center gap-2 p-5 text-xs text-rose-200">
            <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{reportQuery.error.message}</span>
          </CardContent>
        </Card>
      )}

      {reportReady && reportQuery.data && (
        <div className="grid items-start gap-6 lg:grid-cols-3">
          <div className="lg:col-span-2">
            <InvestigationReportView
              report={reportQuery.data}
              activeEvidenceRef={activeEvidenceRef}
              onSelectEvidenceRef={setActiveEvidenceRef}
              onProposeFix={canCreateProposal ? (finding) => openProposalFlow(finding) : undefined}
            />
          </div>
          <div>
            <EvidenceExplorer
              evidence={evidenceItems}
              repositories={repositories}
              activeEvidenceRef={activeEvidenceRef}
              onSelectEvidenceRef={setActiveEvidenceRef}
            />
          </div>
        </div>
      )}

      {/* Linked Action Proposals (Bidirectional Traceability) */}
      <Card>
        <CardHeader className="gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div>
            <CardTitle className="flex items-center gap-2">
              <GitPullRequest className="h-4 w-4 text-sky-400" aria-hidden="true" />
              Linked Action Proposals ({linkedProposals.length})
            </CardTitle>
            <CardDescription>
              Human-gated code and documentation proposals grounded in this investigation&apos;s
              findings and evidence.
            </CardDescription>
          </div>
          <Button asChild variant="outline" size="sm">
            <Link
              to={`/approvals?projectId=${investigation.project_id}&investigationId=${investigation.id}`}
            >
              View in Approvals
            </Link>
          </Button>
        </CardHeader>
        <CardContent className="space-y-3">
          {createdProposal && (
            <div
              role="status"
              className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200"
            >
              <span className="flex items-center gap-2">
                <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
                Proposal &quot;{createdProposal.title}&quot; saved ({createdProposal.status}).
              </span>
              <Link
                to={`/approvals?projectId=${createdProposal.project_id}&investigationId=${investigation.id}&proposalId=${createdProposal.id}`}
                className="font-medium text-sky-300 hover:underline"
              >
                Review in Approvals
              </Link>
            </div>
          )}

          {linkedProposalsQuery.isLoading ? (
            <div className="space-y-2">
              <Skeleton className="h-16 w-full rounded-md" />
              <Skeleton className="h-16 w-full rounded-md" />
            </div>
          ) : linkedProposalsQuery.isError ? (
            <p className="text-xs text-rose-300">{linkedProposalsQuery.error.message}</p>
          ) : linkedProposals.length === 0 ? (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-dashed border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 py-5 text-xs text-[var(--text-secondary)]">
              <span>No action proposals are linked to this investigation yet.</span>
              {canCreateProposal && reportReady && (
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  onClick={() => openProposalFlow(null)}
                >
                  <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                  Create Action Proposal
                </Button>
              )}
            </div>
          ) : (
            <div className="space-y-2.5">
              {linkedProposals.map((proposal) => {
                const execution = executionByProposalId[proposal.id];
                const postMergeSynced =
                  proposal.execution_status === "SUCCEEDED" &&
                  proposal.snapshot_freshness === "OUTDATED" &&
                  Boolean(proposal.latest_branch_snapshot_commit_sha);

                return (
                  <div
                    key={proposal.id}
                    className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3"
                  >
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <ProposalStatusBadge status={proposal.status} />
                        <ProposalActionBadge actionType={proposal.action_type} />
                        <ExecutionStatusBadge status={proposal.execution_status} />
                      </div>
                      <Link
                        to={`/approvals?projectId=${proposal.project_id}&investigationId=${investigation.id}&proposalId=${proposal.id}`}
                        className="block truncate text-sm font-medium text-[var(--text-primary)] hover:text-sky-300 hover:underline"
                      >
                        {proposal.title}
                      </Link>
                      <div className="flex flex-wrap items-center gap-3 text-[11px] text-[var(--text-muted)]">
                        <span className="font-mono">
                          {proposal.repository_full_name ?? proposal.repository_id}
                        </span>
                        {proposal.source_snapshot_branch && (
                          <span className="font-mono">
                            baseline {proposal.source_snapshot_branch} @{" "}
                            {shortSha(proposal.base_commit_sha)} ({proposal.snapshot_freshness})
                          </span>
                        )}
                        {postMergeSynced && proposal.latest_branch_snapshot_commit_sha && (
                          <Badge variant="info" className="font-mono">
                            Post-merge snapshot @{" "}
                            {shortSha(proposal.latest_branch_snapshot_commit_sha)}
                          </Badge>
                        )}
                        {!postMergeSynced &&
                          proposal.latest_branch_snapshot_commit_sha &&
                          proposal.latest_branch_snapshot_commit_sha !== proposal.base_commit_sha && (
                            <span className="font-mono text-sky-300/90">
                              Latest branch snapshot{" "}
                              {shortSha(proposal.latest_branch_snapshot_commit_sha)}
                            </span>
                          )}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      {execution?.pull_request_url && (
                        <Button asChild size="sm" variant="outline">
                          <a
                            href={execution.pull_request_url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            PR #{execution.created_pull_request_number ?? "Link"}
                            <ExternalLink className="h-3 w-3" aria-hidden="true" />
                          </a>
                        </Button>
                      )}
                      <Button asChild size="sm" variant="secondary">
                        <Link
                          to={`/approvals?projectId=${proposal.project_id}&investigationId=${investigation.id}&proposalId=${proposal.id}`}
                        >
                          Inspect
                        </Link>
                      </Button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>

      {orgId && canCreateProposal && (
        <CreateProposalDialog
          open={proposalDialogOpen}
          onOpenChange={(nextOpen) => {
            setProposalDialogOpen(nextOpen);
            if (!nextOpen) {
              setProposalFinding(null);
            }
          }}
          orgId={orgId}
          projects={
            projectQuery.data
              ? [projectQuery.data]
              : [
                  {
                    id: investigation.project_id,
                    organization_id: investigation.organization_id,
                    name: "Current Project",
                    slug: "current-project",
                    description: null,
                    status: "active",
                    created_at: investigation.created_at,
                    updated_at: investigation.updated_at,
                  },
                ]
          }
          initialProjectId={investigation.project_id}
          initialInvestigationId={investigation.id}
          initialFindingId={proposalFinding?.id}
          onCreated={(created) => {
            setCreatedProposal(created);
            void linkedProposalsQuery.refetch();
          }}
        />
      )}
    </div>
  );
}
