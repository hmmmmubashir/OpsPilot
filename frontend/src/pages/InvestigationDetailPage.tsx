import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  AlertCircle,
  ArrowLeft,
  Clock,
  GitBranch,
  GitCommit,
  History,
  Loader2,
} from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDateTime, shortSha } from "@/features/ingestion/formatters";
import { EvidenceExplorer } from "@/features/investigations/EvidenceExplorer";
import { FailureRetryBanner } from "@/features/investigations/FailureRetryBanner";
import { formatDurationMs, formatStageLabel } from "@/features/investigations/formatters";
import { InvestigationReportView } from "@/features/investigations/InvestigationReportView";
import { InvestigationStatusBadge } from "@/features/investigations/InvestigationStatusBadge";
import { InvestigationTimeline } from "@/features/investigations/InvestigationTimeline";
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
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
import { isActiveInvestigationStatus } from "@/types/investigation";

export function InvestigationDetailPage() {
  const { projectId, investigationId } = useParams<{
    projectId: string;
    investigationId: string;
  }>();

  const { activeOrganization, isLoading: orgLoading } = useActiveOrganization();
  const orgId = activeOrganization?.id ?? null;

  const [pollFallback, setPollFallback] = useState(false);
  const [activeEvidenceRef, setActiveEvidenceRef] = useState<string | null>(null);

  const projectQuery = useProjectDetail(orgId, projectId);
  const reposQuery = useProjectRepositories(orgId, projectId, { limit: 100 });
  const detailQuery = useInvestigationDetail(orgId, projectId, investigationId, pollFallback);
  const stepsQuery = useInvestigationSteps(orgId, projectId, investigationId, pollFallback);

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

  const canRetry =
    activeOrganization.role === "owner" ||
    activeOrganization.role === "admin" ||
    activeOrganization.role === "member";

  const evidenceItems = reportQuery.data?.evidence ?? [];
  const isActive = isActiveInvestigationStatus(investigation.status);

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
    </div>
  );
}
