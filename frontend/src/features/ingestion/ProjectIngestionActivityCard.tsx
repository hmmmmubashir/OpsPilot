import { useEffect, useState } from "react";
import {
  Activity,
  AlertCircle,
  Cpu,
  FileText,
  FolderGit2,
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  formatDateTime,
  formatSyncErrorMessage,
  shortSha,
} from "@/features/ingestion/formatters";
import { IngestionStatusBadge } from "@/features/ingestion/IngestionStatusBadge";
import { useProjectDocuments } from "@/hooks/useDocuments";
import { useProjectIngestionJobs, useRetryIngestionJob } from "@/hooks/useIngestionJobs";
import {
  isActiveIngestionStatus,
  isRetryableIngestionStatus,
  type IngestionJob,
  type IngestionJobStatus,
  type IngestionJobType,
} from "@/types/ingestion";
import type { Repository } from "@/types/repository";

interface ProjectIngestionActivityCardProps {
  orgId: string;
  projectId: string;
  repositories: Repository[];
  canRetry: boolean;
}

const PAGE_SIZE = 10;

export function ProjectIngestionActivityCard({
  orgId,
  projectId,
  repositories,
  canRetry,
}: ProjectIngestionActivityCardProps) {
  const [typeFilter, setTypeFilter] = useState<"" | IngestionJobType>("");
  const [statusFilter, setStatusFilter] = useState<"" | IngestionJobStatus>("");
  const [offset, setOffset] = useState(0);
  const [retryingJobId, setRetryingJobId] = useState<string | null>(null);

  useEffect(() => {
    setTypeFilter("");
    setStatusFilter("");
    setOffset(0);
  }, [orgId, projectId]);

  const jobsQuery = useProjectIngestionJobs(orgId, projectId, {
    job_type: typeFilter || undefined,
    status: statusFilter || undefined,
    limit: PAGE_SIZE,
    offset,
  });
  const docsQuery = useProjectDocuments(orgId, projectId, {
    source_type: "uploaded_doc",
    limit: 100,
  });
  const retryMutation = useRetryIngestionJob(orgId, projectId);

  const reposById = new Map(repositories.map((repo) => [repo.id, repo]));
  const docsById = new Map((docsQuery.data?.items ?? []).map((doc) => [doc.id, doc]));

  const jobs = jobsQuery.data?.items ?? [];
  const total = jobsQuery.data?.total ?? 0;
  const activeCount = jobs.filter((job) => isActiveIngestionStatus(job.status)).length;
  const rangeStart = total === 0 ? 0 : offset + 1;
  const rangeEnd = Math.min(offset + jobs.length, total);

  function resolveTargetLabel(job: IngestionJob): { label: string; sublabel: string | null } {
    if (job.job_type === "repo_sync") {
      const repo = job.repository_id ? reposById.get(job.repository_id) : undefined;
      return {
        label: repo?.full_name ?? "Connected Repository",
        sublabel: job.target_commit_sha ? `commit ${shortSha(job.target_commit_sha)}` : null,
      };
    }
    if (job.job_type === "investigation") {
      const repo = job.repository_id ? reposById.get(job.repository_id) : undefined;
      return {
        label: repo?.full_name ?? "AI Investigation",
        sublabel: job.target_commit_sha
          ? `commit ${shortSha(job.target_commit_sha)}`
          : "Project scope",
      };
    }
    if (job.job_type === "knowledge_index" || job.job_type === "code_analysis") {
      const repo = job.repository_id ? reposById.get(job.repository_id) : undefined;
      const doc = job.document_id ? docsById.get(job.document_id) : undefined;
      return {
        label: repo?.full_name ?? doc?.title ?? doc?.filename ?? "Project Knowledge",
        sublabel: job.target_commit_sha ? `commit ${shortSha(job.target_commit_sha)}` : null,
      };
    }
    const doc = job.document_id ? docsById.get(job.document_id) : undefined;
    return {
      label: doc?.title ?? doc?.filename ?? "Uploaded Document",
      sublabel: doc && doc.title !== doc.filename ? doc.filename : null,
    };
  }

  async function handleRetry(jobId: string) {
    retryMutation.reset();
    setRetryingJobId(jobId);
    try {
      await retryMutation.mutateAsync(jobId);
    } catch {
      // Surfaced via retryMutation.error
    } finally {
      setRetryingJobId(null);
    }
  }

  return (
    <Card>
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <CardTitle>Ingestion Activity</CardTitle>
            {jobsQuery.isSuccess && (
              <Badge variant="secondary" className="font-mono">
                {total}
              </Badge>
            )}
            {activeCount > 0 && (
              <Badge variant="info" className="font-mono">
                {activeCount} active
              </Badge>
            )}
          </div>
          <CardDescription className="mt-1">
            Unified repository synchronization and document extraction jobs backed by PostgreSQL.
          </CardDescription>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Filter ingestion activity by type"
            value={typeFilter}
            onChange={(event) => {
              setTypeFilter(event.target.value as "" | IngestionJobType);
              setOffset(0);
            }}
            className="flex h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
          >
            <option value="">All job types</option>
            <option value="repo_sync">Repository Sync</option>
            <option value="doc_extract">Document Extraction</option>
            <option value="knowledge_index">Knowledge Indexing</option>
            <option value="code_analysis">OSKE Analysis</option>
            <option value="investigation">AI Investigation</option>
          </select>

          <select
            aria-label="Filter ingestion activity by status"
            value={statusFilter}
            onChange={(event) => {
              setStatusFilter(event.target.value as "" | IngestionJobStatus);
              setOffset(0);
            }}
            className="flex h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
          >
            <option value="">All statuses</option>
            <option value="queued">Queued</option>
            <option value="running">Running</option>
            <option value="completed">Completed</option>
            <option value="partial">Partial</option>
            <option value="failed">Failed</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </div>
      </CardHeader>

      <CardContent className="space-y-3">
        {retryMutation.error && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
            <span>{formatSyncErrorMessage(retryMutation.error)}</span>
          </div>
        )}

        {jobsQuery.isLoading ? (
          <div className="space-y-2" aria-label="Loading ingestion activity">
            <Skeleton className="h-12 w-full rounded-md" />
            <Skeleton className="h-12 w-full rounded-md" />
          </div>
        ) : jobsQuery.isError ? (
          <div
            role="alert"
            className="flex items-center justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
          >
            <span>Failed to load ingestion activity: {jobsQuery.error.message}</span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => jobsQuery.refetch()}
            >
              Retry
            </Button>
          </div>
        ) : jobs.length === 0 ? (
          <EmptyState
            icon={Activity}
            title="No ingestion activity recorded"
            description="Synchronize a connected repository or upload documentation to monitor background extraction progress here."
          />
        ) : (
          <div className="overflow-hidden rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Type</TableHead>
                  <TableHead>Target</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Progress</TableHead>
                  <TableHead>Created / Completed</TableHead>
                  <TableHead>Error / Note</TableHead>
                  {canRetry && <TableHead className="text-right">Action</TableHead>}
                </TableRow>
              </TableHeader>
              <TableBody>
                {jobs.map((job) => {
                  const target = resolveTargetLabel(job);
                  const retryable = canRetry && isRetryableIngestionStatus(job.status);

                  return (
                    <TableRow key={job.id}>
                      <TableCell>
                        <div className="flex items-center gap-1.5 text-xs font-medium text-[var(--text-primary)]">
                          {job.job_type === "repo_sync" ? (
                            <>
                              <FolderGit2 className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                              Repo Sync
                            </>
                          ) : job.job_type === "investigation" ? (
                            <>
                              <SearchCode className="h-3.5 w-3.5 text-violet-400" aria-hidden="true" />
                              Investigation
                            </>
                          ) : job.job_type === "knowledge_index" || job.job_type === "code_analysis" ? (
                            <>
                              <Cpu className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
                              {job.job_type === "knowledge_index" ? "Knowledge Index" : "OSKE Analysis"}
                            </>
                          ) : (
                            <>
                              <FileText className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                              Doc Extract
                            </>
                          )}
                        </div>
                      </TableCell>
                      <TableCell>
                        <p className="font-mono text-xs text-[var(--text-primary)]">
                          {target.label}
                        </p>
                        {target.sublabel && (
                          <p className="font-mono text-[11px] text-[var(--text-muted)]">
                            {target.sublabel}
                          </p>
                        )}
                      </TableCell>
                      <TableCell>
                        <IngestionStatusBadge status={job.status} />
                      </TableCell>
                      <TableCell className="font-mono text-[11px] text-[var(--text-secondary)]">
                        {job.processed_items}/{job.total_items} processed
                        {job.skipped_items > 0 ? ` · ${job.skipped_items} skipped` : ""}
                        {job.failed_items > 0 ? ` · ${job.failed_items} failed` : ""}
                      </TableCell>
                      <TableCell className="text-xs text-[var(--text-secondary)]">
                        <div>{formatDateTime(job.created_at)}</div>
                        <div className="text-[11px] text-[var(--text-muted)]">
                          {job.completed_at
                            ? `Done ${formatDateTime(job.completed_at)}`
                            : job.started_at
                              ? `Started ${formatDateTime(job.started_at)}`
                              : "Waiting in queue"}
                        </div>
                      </TableCell>
                      <TableCell className="max-w-xs text-xs">
                        {job.error_message ? (
                          <span className="text-rose-300">
                            {job.error_code ? `${job.error_code}: ` : ""}
                            {job.error_message}
                          </span>
                        ) : (
                          <span className="text-[var(--text-muted)]">—</span>
                        )}
                      </TableCell>
                      {canRetry && (
                        <TableCell className="text-right">
                          {retryable ? (
                            <Button
                              type="button"
                              variant="outline"
                              size="sm"
                              disabled={retryMutation.isPending && retryingJobId === job.id}
                              onClick={() => handleRetry(job.id)}
                            >
                              <RefreshCw
                                className={`h-3 w-3 ${
                                  retryMutation.isPending && retryingJobId === job.id
                                    ? "animate-spin"
                                    : ""
                                }`}
                                aria-hidden="true"
                              />
                              Retry
                            </Button>
                          ) : (
                            <span className="text-[11px] text-[var(--text-muted)]">—</span>
                          )}
                        </TableCell>
                      )}
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>

            {total > PAGE_SIZE && (
              <div className="flex items-center justify-between border-t border-[var(--border-subtle)] px-4 py-2.5 text-xs text-[var(--text-secondary)]">
                <span>
                  Showing {rangeStart}–{rangeEnd} of {total} jobs
                </span>
                <div className="flex items-center gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={offset === 0 || jobsQuery.isFetching}
                    onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                  >
                    Previous
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={offset + PAGE_SIZE >= total || jobsQuery.isFetching}
                    onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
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
