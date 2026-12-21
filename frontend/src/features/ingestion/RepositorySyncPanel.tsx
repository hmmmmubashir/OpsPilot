import { useEffect, useState } from "react";
import {
  AlertCircle,
  FileCode2,
  GitBranch,
  History,
  Loader2,
  RefreshCw,
  Search,
  ShieldAlert,
  X,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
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
import { DocumentStatusBadge } from "@/features/ingestion/DocumentStatusBadge";
import { ForceSyncDialog } from "@/features/ingestion/ForceSyncDialog";
import {
  formatBytes,
  formatDateTime,
  formatSyncErrorMessage,
  shortSha,
} from "@/features/ingestion/formatters";
import { IngestionStatusBadge } from "@/features/ingestion/IngestionStatusBadge";
import { useRetryIngestionJob } from "@/hooks/useIngestionJobs";
import {
  useRepositorySyncJobs,
  useSyncedRepositoryFiles,
  useTriggerRepositorySync,
} from "@/hooks/useRepositorySync";
import {
  isActiveIngestionStatus,
  isRetryableIngestionStatus,
  type IngestionJob,
} from "@/types/ingestion";
import type { Repository } from "@/types/repository";

interface RepositorySyncPanelProps {
  orgId: string;
  projectId: string;
  repository: Repository;
  canSync: boolean;
  defaultTab?: "history" | "files";
}

const JOBS_PAGE_SIZE = 10;
const FILES_PAGE_SIZE = 12;

export function RepositorySyncPanel({
  orgId,
  projectId,
  repository,
  canSync,
  defaultTab = "history",
}: RepositorySyncPanelProps) {
  const [activeTab, setActiveTab] = useState<"history" | "files">(defaultTab);
  const [jobsOffset, setJobsOffset] = useState(0);
  const [filesSearch, setFilesSearch] = useState("");
  const [filesOffset, setFilesOffset] = useState(0);
  const [forceDialogOpen, setForceDialogOpen] = useState(false);
  const [actionBanner, setActionBanner] = useState<string | null>(null);
  const [retryingJobId, setRetryingJobId] = useState<string | null>(null);

  useEffect(() => {
    setJobsOffset(0);
    setFilesSearch("");
    setFilesOffset(0);
    setActionBanner(null);
  }, [orgId, projectId, repository.id]);

  const jobsQuery = useRepositorySyncJobs(
    orgId,
    projectId,
    repository.id,
    { limit: JOBS_PAGE_SIZE, offset: jobsOffset },
    true,
  );
  const trimmedFilesSearch = filesSearch.trim();
  const filesQuery = useSyncedRepositoryFiles(
    orgId,
    projectId,
    repository.id,
    {
      search: trimmedFilesSearch || undefined,
      limit: FILES_PAGE_SIZE,
      offset: filesOffset,
    },
    activeTab === "files",
  );

  const syncMutation = useTriggerRepositorySync(orgId, projectId);
  const retryMutation = useRetryIngestionJob(orgId, projectId);

  const jobs = jobsQuery.data?.items ?? [];
  const jobsTotal = jobsQuery.data?.total ?? 0;
  const activeJob: IngestionJob | undefined = jobs.find((job) =>
    isActiveIngestionStatus(job.status),
  );

  const files = filesQuery.data?.items ?? [];
  const filesTotal = filesQuery.data?.total ?? 0;
  const filesRangeStart = filesTotal === 0 ? 0 : filesOffset + 1;
  const filesRangeEnd = Math.min(filesOffset + files.length, filesTotal);

  const integrationDisconnected = repository.integration_id === null;

  async function handleStartSync(force: boolean) {
    setActionBanner(null);
    syncMutation.reset();
    retryMutation.reset();
    try {
      const started = await syncMutation.mutateAsync({ repoId: repository.id, force });
      setForceDialogOpen(false);
      setActionBanner(
        force
          ? `Queued forced synchronization (${started.status}).`
          : `Queued repository synchronization (${started.status}).`,
      );
    } catch {
      setForceDialogOpen(false);
    }
  }

  async function handleRetryJob(jobId: string) {
    setActionBanner(null);
    syncMutation.reset();
    retryMutation.reset();
    setRetryingJobId(jobId);
    try {
      const retried = await retryMutation.mutateAsync(jobId);
      setActionBanner(`Re-queued repository synchronization (${retried.status}).`);
    } catch {
      // Displayed via retryMutation.error
    } finally {
      setRetryingJobId(null);
    }
  }

  const mutationError = syncMutation.error || retryMutation.error;

  return (
    <div
      className="space-y-4 border-t border-[var(--border-subtle)] bg-[var(--bg-surface)]/50 px-4 py-4"
      aria-label={`Synchronization workspace for ${repository.full_name}`}
    >
      {/* Controls & Repository Sync Summary */}
      <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
        <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-secondary)]">
          <span className="inline-flex items-center gap-1.5 font-mono text-[var(--text-primary)]">
            <GitBranch className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
            {repository.default_branch}
          </span>
          <span aria-hidden="true">·</span>
          <span>
            Last commit:{" "}
            <code className="rounded bg-[var(--bg-canvas)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-primary)]">
              {shortSha(repository.last_indexed_commit_sha)}
            </code>
          </span>
          <span aria-hidden="true">·</span>
          <span>Last synced: {formatDateTime(repository.last_synced_at)}</span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {canSync ? (
            <>
              <Button
                type="button"
                size="sm"
                disabled={
                  syncMutation.isPending ||
                  Boolean(activeJob) ||
                  integrationDisconnected
                }
                onClick={() => handleStartSync(false)}
              >
                <RefreshCw
                  className={`h-3.5 w-3.5 ${
                    syncMutation.isPending || activeJob ? "animate-spin" : ""
                  }`}
                  aria-hidden="true"
                />
                {activeJob
                  ? activeJob.status === "running"
                    ? "Sync Running"
                    : "Sync Queued"
                  : syncMutation.isPending
                    ? "Queueing..."
                    : "Sync Now"}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={
                  syncMutation.isPending ||
                  Boolean(activeJob) ||
                  integrationDisconnected
                }
                onClick={() => setForceDialogOpen(true)}
              >
                Force Sync
              </Button>
            </>
          ) : (
            <Badge variant="secondary">Read-only (Viewer)</Badge>
          )}
        </div>
      </div>

      {integrationDisconnected && (
        <div
          role="status"
          className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
        >
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
          <span>
            This repository&apos;s GitHub App installation is disconnected. Reconnect an active
            installation under Integrations before starting a new sync. Previously synced metadata
            remains viewable below.
          </span>
        </div>
      )}

      {actionBanner && !mutationError && (
        <div
          role="status"
          className="flex items-center justify-between gap-2 rounded-md border border-sky-500/30 bg-sky-500/10 px-3 py-2 text-xs text-sky-200"
        >
          <span>{actionBanner}</span>
          <button
            type="button"
            aria-label="Dismiss sync notice"
            onClick={() => setActionBanner(null)}
            className="rounded-sm p-0.5 text-sky-300 hover:text-sky-100"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {mutationError && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
          <span>{formatSyncErrorMessage(mutationError)}</span>
        </div>
      )}

      {repository.last_error_message && !activeJob && repository.index_status === "failed" && (
        <div
          role="status"
          className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
          <span>Last sync error: {repository.last_error_message}</span>
        </div>
      )}

      {/* Active Job Progress Callout */}
      {activeJob && (
        <div
          role="status"
          aria-label="Active repository synchronization progress"
          className="rounded-md border border-sky-500/30 bg-sky-500/10 p-3 text-xs"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Loader2 className="h-4 w-4 animate-spin text-sky-400" aria-hidden="true" />
              <span className="font-medium text-sky-100">
                Synchronization {activeJob.status === "running" ? "in progress" : "queued"}
                {activeJob.force_sync ? " (Force sync)" : ""}
              </span>
              <IngestionStatusBadge status={activeJob.status} />
            </div>
            {activeJob.target_commit_sha && (
              <span className="font-mono text-[11px] text-sky-200">
                Commit {shortSha(activeJob.target_commit_sha)}
              </span>
            )}
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-4 font-mono text-[11px] text-sky-200/90">
            <span>Total eligible: {activeJob.total_items}</span>
            <span>Processed: {activeJob.processed_items}</span>
            <span>Skipped: {activeJob.skipped_items}</span>
            <span>Failed: {activeJob.failed_items}</span>
            <span>
              Attempt {activeJob.attempt_count}/{activeJob.max_attempts}
            </span>
          </div>
        </div>
      )}

      {/* Sub-navigation Tabs */}
      <div
        role="tablist"
        aria-label={`Repository views for ${repository.full_name}`}
        className="flex flex-wrap items-center gap-2 border-b border-[var(--border-subtle)] pb-2"
      >
        <Button
          type="button"
          role="tab"
          aria-selected={activeTab === "history"}
          variant={activeTab === "history" ? "secondary" : "ghost"}
          size="sm"
          onClick={() => setActiveTab("history")}
        >
          <History className="h-3.5 w-3.5" aria-hidden="true" />
          Synchronization History
          {jobsQuery.isSuccess && (
            <Badge variant="secondary" className="ml-1 font-mono text-[10px]">
              {jobsTotal}
            </Badge>
          )}
        </Button>

        <Button
          type="button"
          role="tab"
          aria-selected={activeTab === "files"}
          variant={activeTab === "files" ? "secondary" : "ghost"}
          size="sm"
          onClick={() => setActiveTab("files")}
        >
          <FileCode2 className="h-3.5 w-3.5" aria-hidden="true" />
          Ingested Source Files
          {filesQuery.isSuccess && (
            <Badge variant="secondary" className="ml-1 font-mono text-[10px]">
              {filesTotal}
            </Badge>
          )}
        </Button>
      </div>

      {/* Tab Panel: Synchronization History */}
      {activeTab === "history" && (
        <div role="tabpanel" aria-label="Synchronization History">
          {jobsQuery.isLoading ? (
            <div className="space-y-2" aria-label="Loading synchronization history">
              <Skeleton className="h-12 w-full rounded-md" />
              <Skeleton className="h-12 w-full rounded-md" />
            </div>
          ) : jobsQuery.isError ? (
            <div
              role="alert"
              className="flex items-center justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
            >
              <span>Failed to load sync history: {jobsQuery.error.message}</span>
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
              icon={History}
              title="No synchronization runs yet"
              description="Click Sync Now to fetch eligible source files from this GitHub repository."
            />
          ) : (
            <div className="overflow-hidden rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Status</TableHead>
                    <TableHead>Commit</TableHead>
                    <TableHead>Counts</TableHead>
                    <TableHead>Started</TableHead>
                    <TableHead>Completed</TableHead>
                    <TableHead>Summary</TableHead>
                    {canSync && <TableHead className="text-right">Action</TableHead>}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {jobs.map((job) => {
                    const retryable =
                      canSync && isRetryableIngestionStatus(job.status) && !activeJob;
                    return (
                      <TableRow key={job.id}>
                        <TableCell>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <IngestionStatusBadge status={job.status} />
                            {job.force_sync && (
                              <Badge variant="secondary" className="text-[10px]">
                                Force
                              </Badge>
                            )}
                          </div>
                        </TableCell>
                        <TableCell className="font-mono text-xs text-[var(--text-primary)]">
                          {shortSha(job.target_commit_sha)}
                        </TableCell>
                        <TableCell className="font-mono text-[11px] text-[var(--text-secondary)]">
                          {job.processed_items} processed · {job.skipped_items} skipped ·{" "}
                          {job.failed_items} failed
                        </TableCell>
                        <TableCell className="text-xs text-[var(--text-secondary)]">
                          {formatDateTime(job.started_at)}
                        </TableCell>
                        <TableCell className="text-xs text-[var(--text-secondary)]">
                          {formatDateTime(job.completed_at)}
                        </TableCell>
                        <TableCell className="max-w-xs text-xs">
                          {job.error_message ? (
                            <span className="text-rose-300">
                              {job.error_code ? `${job.error_code}: ` : ""}
                              {job.error_message}
                            </span>
                          ) : (
                            <span className="text-[var(--text-muted)]">
                              {job.total_items > 0
                                ? `${job.total_items} discovered`
                                : job.status === "completed"
                                  ? "Up to date"
                                  : "—"}
                            </span>
                          )}
                        </TableCell>
                        {canSync && (
                          <TableCell className="text-right">
                            {retryable ? (
                              <Button
                                type="button"
                                variant="outline"
                                size="sm"
                                disabled={
                                  retryMutation.isPending && retryingJobId === job.id
                                }
                                onClick={() => handleRetryJob(job.id)}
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

              {jobsTotal > JOBS_PAGE_SIZE && (
                <div className="flex items-center justify-between border-t border-[var(--border-subtle)] px-3 py-2 text-xs text-[var(--text-secondary)]">
                  <span>
                    Showing {jobsOffset + 1}–{Math.min(jobsOffset + jobs.length, jobsTotal)} of{" "}
                    {jobsTotal}
                  </span>
                  <div className="flex items-center gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={jobsOffset === 0 || jobsQuery.isFetching}
                      onClick={() => setJobsOffset((prev) => Math.max(0, prev - JOBS_PAGE_SIZE))}
                    >
                      Previous
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={jobsOffset + JOBS_PAGE_SIZE >= jobsTotal || jobsQuery.isFetching}
                      onClick={() => setJobsOffset((prev) => prev + JOBS_PAGE_SIZE)}
                    >
                      Next
                    </Button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Tab Panel: Ingested Source Files */}
      {activeTab === "files" && (
        <div role="tabpanel" aria-label="Ingested Source Files" className="space-y-3">
          <div className="flex flex-col justify-between gap-2 sm:flex-row sm:items-center">
            <p className="text-[11px] text-[var(--text-muted)]">
              Ingested source files (metadata only). Raw file content preview and vector indexing
              are handled outside this view.
            </p>
            <div className="relative w-full sm:w-64">
              <Search
                className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]"
                aria-hidden="true"
              />
              <Input
                aria-label={`Search ingested files in ${repository.full_name}`}
                placeholder="Filter by file path..."
                value={filesSearch}
                onChange={(event) => {
                  setFilesSearch(event.target.value);
                  setFilesOffset(0);
                }}
                className="h-8 pl-8 pr-7 text-xs"
              />
              {filesSearch && (
                <button
                  type="button"
                  aria-label="Clear file path filter"
                  onClick={() => {
                    setFilesSearch("");
                    setFilesOffset(0);
                  }}
                  className="absolute top-1/2 right-2 -translate-y-1/2 text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          </div>

          {filesQuery.isLoading ? (
            <div className="space-y-2" aria-label="Loading ingested repository files">
              <Skeleton className="h-12 w-full rounded-md" />
              <Skeleton className="h-12 w-full rounded-md" />
              <Skeleton className="h-12 w-full rounded-md" />
            </div>
          ) : filesQuery.isError ? (
            <div
              role="alert"
              className="flex items-center justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
            >
              <span>Failed to load ingested files: {filesQuery.error.message}</span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => filesQuery.refetch()}
              >
                Retry
              </Button>
            </div>
          ) : files.length === 0 ? (
            trimmedFilesSearch ? (
              <EmptyState
                icon={FileCode2}
                title="No matching ingested source files"
                description="No ingested repository files match that file path search."
                action={
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      setFilesSearch("");
                      setFilesOffset(0);
                    }}
                  >
                    Reset filter
                  </Button>
                }
              />
            ) : (
              <EmptyState
                icon={FileCode2}
                title="No ingested source files yet"
                description="Run repository synchronization to inspect eligible source files and track commit versions."
              />
            )
          ) : (
            <div className="overflow-hidden rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>File Path</TableHead>
                    <TableHead>Language</TableHead>
                    <TableHead>Size</TableHead>
                    <TableHead>Lines</TableHead>
                    <TableHead>Commit / Version</TableHead>
                    <TableHead>Status</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {files.map((file) => (
                    <TableRow key={file.id}>
                      <TableCell className="max-w-xs truncate font-mono text-xs text-[var(--text-primary)]">
                        {file.file_path}
                      </TableCell>
                      <TableCell className="text-xs text-[var(--text-secondary)]">
                        {file.language ?? "—"}
                      </TableCell>
                      <TableCell className="font-mono text-xs text-[var(--text-secondary)]">
                        {formatBytes(file.current_version?.size_bytes)}
                      </TableCell>
                      <TableCell className="font-mono text-xs text-[var(--text-secondary)]">
                        {file.current_version?.line_count ?? "—"}
                      </TableCell>
                      <TableCell className="font-mono text-xs text-[var(--text-secondary)]">
                        {shortSha(file.last_commit_sha ?? file.current_version?.commit_sha)}
                        {file.current_version ? ` · v${file.current_version.version_number}` : ""}
                      </TableCell>
                      <TableCell>
                        <DocumentStatusBadge status={file.status} />
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>

              <div className="flex items-center justify-between border-t border-[var(--border-subtle)] px-3 py-2 text-xs text-[var(--text-secondary)]">
                <span>
                  Showing {filesRangeStart}–{filesRangeEnd} of {filesTotal} ingested files
                </span>
                <div className="flex items-center gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={filesOffset === 0 || filesQuery.isFetching}
                    onClick={() =>
                      setFilesOffset((prev) => Math.max(0, prev - FILES_PAGE_SIZE))
                    }
                  >
                    Previous
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={
                      filesOffset + FILES_PAGE_SIZE >= filesTotal || filesQuery.isFetching
                    }
                    onClick={() => setFilesOffset((prev) => prev + FILES_PAGE_SIZE)}
                  >
                    Next
                  </Button>
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      {canSync && (
        <ForceSyncDialog
          repository={repository}
          open={forceDialogOpen}
          isSubmitting={syncMutation.isPending}
          onOpenChange={setForceDialogOpen}
          onConfirm={() => handleStartSync(true)}
        />
      )}
    </div>
  );
}
