import { Link } from "react-router-dom";
import {
  AlertCircle,
  ArrowRight,
  Clock,
  FileSearch,
  GitBranch,
  GitCommit,
  RefreshCw,
  SearchCode,
} from "lucide-react";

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
import { formatDateTime, shortSha } from "@/features/ingestion/formatters";
import { formatDurationMs, formatStageLabel } from "@/features/investigations/formatters";
import { InvestigationStatusBadge } from "@/features/investigations/InvestigationStatusBadge";
import type { Investigation, InvestigationStatus } from "@/types/investigation";
import type { Repository } from "@/types/repository";

const STATUS_FILTERS: Array<{ label: string; value?: InvestigationStatus }> = [
  { label: "All", value: undefined },
  { label: "Queued", value: "queued" },
  { label: "Running", value: "running" },
  { label: "Completed", value: "completed" },
  { label: "Partial", value: "partial" },
  { label: "Failed", value: "failed" },
];

interface InvestigationListCardProps {
  projectId: string;
  items: Investigation[];
  total: number;
  limit: number;
  offset: number;
  statusFilter: InvestigationStatus | undefined;
  repositories: Repository[];
  isLoading: boolean;
  isFetching: boolean;
  isError: boolean;
  errorMessage?: string;
  onStatusFilterChange: (status: InvestigationStatus | undefined) => void;
  onOffsetChange: (nextOffset: number) => void;
  onRefresh: () => void;
}

export function InvestigationListCard({
  projectId,
  items,
  total,
  limit,
  offset,
  statusFilter,
  repositories,
  isLoading,
  isFetching,
  isError,
  errorMessage,
  onStatusFilterChange,
  onOffsetChange,
  onRefresh,
}: InvestigationListCardProps) {
  const repoMap = new Map(repositories.map((repo) => [repo.id, repo.full_name]));
  const hasPrev = offset > 0;
  const hasNext = offset + limit < total;

  return (
    <Card>
      <CardHeader className="gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <CardTitle>Project Investigations</CardTitle>
          <CardDescription>
            {total} persisted investigation{total === 1 ? "" : "s"} in this project.
          </CardDescription>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex flex-wrap items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-1">
            {STATUS_FILTERS.map((opt) => {
              const active = statusFilter === opt.value;
              return (
                <button
                  key={opt.label}
                  type="button"
                  onClick={() => onStatusFilterChange(opt.value)}
                  className={`rounded px-2.5 py-1 text-xs font-medium transition-colors ${
                    active
                      ? "bg-[var(--bg-surface-elevated)] text-[var(--text-primary)]"
                      : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                  }`}
                >
                  {opt.label}
                </button>
              );
            })}
          </div>

          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={onRefresh}
            disabled={isFetching}
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${isFetching ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            Refresh
          </Button>
        </div>
      </CardHeader>

      <CardContent>
        {isLoading ? (
          <div className="space-y-3" aria-label="Loading investigations">
            <Skeleton className="h-20 w-full rounded-md" />
            <Skeleton className="h-20 w-full rounded-md" />
            <Skeleton className="h-20 w-full rounded-md" />
          </div>
        ) : isError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 p-4 text-xs text-rose-200"
          >
            <div className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span>{errorMessage || "Unable to load project investigations."}</span>
            </div>
            <Button type="button" size="sm" variant="outline" onClick={onRefresh}>
              Retry load
            </Button>
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            icon={SearchCode}
            title={
              statusFilter ? `No ${statusFilter} investigations` : "No active investigations"
            }
            description={
              statusFilter
                ? "Clear or switch the status filter to inspect other project investigations."
                : "Submit a question above to inspect repository behavior with verified citations and live agent steps."
            }
          />
        ) : (
          <div className="space-y-3">
            <ul className="divide-y divide-[var(--border-subtle)] rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
              {items.map((inv) => {
                const repoName = inv.repository_id
                  ? repoMap.get(inv.repository_id) ?? "Scoped Repository"
                  : "All Project Sources";
                const commitLabel = inv.resolved_commit_sha
                  ? shortSha(inv.resolved_commit_sha)
                  : inv.snapshot_id
                    ? "Pinned snapshot"
                    : null;

                return (
                  <li key={inv.id} className="p-4 transition-colors hover:bg-[var(--bg-surface)]">
                    <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                      <div className="min-w-0 flex-1 space-y-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <InvestigationStatusBadge status={inv.status} />
                          <Badge variant="secondary">
                            <GitBranch className="h-3 w-3" aria-hidden="true" />
                            {repoName}
                          </Badge>
                          <Badge variant="secondary">{inv.source_scope}</Badge>
                          {commitLabel && (
                            <Badge variant="info">
                              <GitCommit className="h-3 w-3" aria-hidden="true" />
                              {commitLabel}
                            </Badge>
                          )}
                          {inv.current_stage && (
                            <span className="text-[11px] text-[var(--text-muted)]">
                              Stage: {formatStageLabel(inv.current_stage)}
                            </span>
                          )}
                        </div>

                        <Link
                          to={`/projects/${projectId}/investigations/${inv.id}`}
                          className="block text-sm font-medium text-[var(--text-primary)] hover:text-sky-300"
                        >
                          {inv.question}
                        </Link>

                        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-[var(--text-secondary)]">
                          <span>Created {formatDateTime(inv.created_at)}</span>
                          {inv.completed_at && (
                            <span>Completed {formatDateTime(inv.completed_at)}</span>
                          )}
                          <span className="inline-flex items-center gap-1">
                            <Clock className="h-3 w-3 text-[var(--text-muted)]" aria-hidden="true" />
                            {formatDurationMs(inv.duration_ms, inv.started_at, inv.completed_at)}
                          </span>
                          {(inv.evidence_count > 0 || inv.finding_count > 0) && (
                            <span className="inline-flex items-center gap-1">
                              <FileSearch
                                className="h-3 w-3 text-[var(--text-muted)]"
                                aria-hidden="true"
                              />
                              {inv.evidence_count} evidence · {inv.supported_finding_count}/
                              {inv.finding_count} supported
                            </span>
                          )}
                        </div>

                        {inv.status === "failed" && inv.error_message && (
                          <p className="text-xs text-rose-300/90">{inv.error_message}</p>
                        )}
                      </div>

                      <Button asChild size="sm" variant="outline" className="shrink-0">
                        <Link to={`/projects/${projectId}/investigations/${inv.id}`}>
                          Inspect
                          <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                        </Link>
                      </Button>
                    </div>
                  </li>
                );
              })}
            </ul>

            {total > limit && (
              <div className="flex items-center justify-between pt-2 text-xs text-[var(--text-secondary)]">
                <span>
                  Showing {offset + 1}–{Math.min(offset + items.length, total)} of {total}
                </span>
                <div className="flex items-center gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={!hasPrev}
                    onClick={() => onOffsetChange(Math.max(0, offset - limit))}
                  >
                    Previous
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={!hasNext}
                    onClick={() => onOffsetChange(offset + limit)}
                  >
                    Next
                  </Button>
                </div>
              </div>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
