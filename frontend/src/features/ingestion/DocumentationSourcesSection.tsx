import { useEffect, useState } from "react";
import {
  AlertCircle,
  BookOpen,
  Eye,
  FileUp,
  RefreshCw,
  Search,
  Trash2,
  X,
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
import { DeleteDocumentDialog } from "@/features/ingestion/DeleteDocumentDialog";
import { DocumentPreviewDialog } from "@/features/ingestion/DocumentPreviewDialog";
import { DocumentStatusBadge } from "@/features/ingestion/DocumentStatusBadge";
import { DocumentUploadDialog } from "@/features/ingestion/DocumentUploadDialog";
import {
  formatBytes,
  formatDateTime,
  formatDocumentFormat,
  formatSyncErrorMessage,
} from "@/features/ingestion/formatters";
import { useProjectDocuments } from "@/hooks/useDocuments";
import { useProjectIngestionJobs, useRetryIngestionJob } from "@/hooks/useIngestionJobs";
import {
  DOCUMENT_FORMAT_OPTIONS,
  type DocumentStatus,
  type DocumentUploadResponse,
  type ProjectDocument,
} from "@/types/document";
import { isRetryableIngestionStatus, type IngestionJob } from "@/types/ingestion";

interface DocumentationSourcesSectionProps {
  orgId: string;
  projectId: string;
  canModify: boolean;
}

const PAGE_SIZE = 10;

export function DocumentationSourcesSection({
  orgId,
  projectId,
  canModify,
}: DocumentationSourcesSectionProps) {
  const [search, setSearch] = useState("");
  const [mimeFilter, setMimeFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState<"" | DocumentStatus>("");
  const [offset, setOffset] = useState(0);

  const [uploadOpen, setUploadOpen] = useState(false);
  const [previewDocId, setPreviewDocId] = useState<string | null>(null);
  const [docToDelete, setDocToDelete] = useState<ProjectDocument | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [retryingDocId, setRetryingDocId] = useState<string | null>(null);

  useEffect(() => {
    setSearch("");
    setMimeFilter("");
    setStatusFilter("");
    setOffset(0);
    setUploadOpen(false);
    setPreviewDocId(null);
    setDocToDelete(null);
    setNotice(null);
  }, [orgId, projectId]);

  const trimmedSearch = search.trim();
  const docsQuery = useProjectDocuments(orgId, projectId, {
    source_type: "uploaded_doc",
    mime_type: mimeFilter || undefined,
    status: statusFilter || undefined,
    search: trimmedSearch || undefined,
    limit: PAGE_SIZE,
    offset,
  });

  // Load doc extraction jobs so failed documents can offer direct Retry.
  const docJobsQuery = useProjectIngestionJobs(orgId, projectId, {
    job_type: "doc_extract",
    limit: 50,
  });
  const retryMutation = useRetryIngestionJob(orgId, projectId);

  const latestJobByDocumentId = new Map<string, IngestionJob>();
  for (const job of docJobsQuery.data?.items ?? []) {
    if (job.document_id && !latestJobByDocumentId.has(job.document_id)) {
      latestJobByDocumentId.set(job.document_id, job);
    }
  }

  const docs = docsQuery.data?.items ?? [];
  const total = docsQuery.data?.total ?? 0;
  const hasFilters = Boolean(trimmedSearch || mimeFilter || statusFilter);
  const rangeStart = total === 0 ? 0 : offset + 1;
  const rangeEnd = Math.min(offset + docs.length, total);

  function handleUploaded(response: DocumentUploadResponse) {
    setNotice(
      `Uploaded "${response.document.title}". Background extraction is ${response.ingestion_job.status}.`,
    );
  }

  function handleDeleted(document: ProjectDocument) {
    setNotice(`Deleted "${document.title}".`);
  }

  async function handleRetryForDocument(documentId: string) {
    const job = latestJobByDocumentId.get(documentId);
    if (!job || !isRetryableIngestionStatus(job.status)) {
      return;
    }
    setNotice(null);
    retryMutation.reset();
    setRetryingDocId(documentId);
    try {
      const retried = await retryMutation.mutateAsync(job.id);
      setNotice(`Re-queued extraction job (${retried.status}).`);
    } catch {
      // Displayed via retryMutation.error
    } finally {
      setRetryingDocId(null);
    }
  }

  return (
    <Card>
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <div className="flex items-center gap-2">
            <CardTitle>Documentation Sources</CardTitle>
            {docsQuery.isSuccess && (
              <Badge variant="secondary" className="font-mono">
                {total}
              </Badge>
            )}
          </div>
          <CardDescription className="mt-1">
            Upload technical specs, runbooks, and architecture guides (PDF, DOCX, Markdown, TXT,
            RST). Extracted text is stored safely; vector indexing arrives in Task 08.
          </CardDescription>
        </div>

        {canModify ? (
          <Button type="button" size="sm" onClick={() => setUploadOpen(true)}>
            <FileUp className="h-3.5 w-3.5" aria-hidden="true" />
            Upload Document
          </Button>
        ) : (
          <Badge variant="secondary">Read-only (Viewer)</Badge>
        )}
      </CardHeader>

      <CardContent className="space-y-4">
        {/* Search & Filters */}
        <div className="grid gap-3 md:grid-cols-3">
          <div className="relative">
            <Search
              className="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]"
              aria-hidden="true"
            />
            <Input
              aria-label="Search uploaded documents"
              placeholder="Search title or filename..."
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
                aria-label="Clear document search"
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
            aria-label="Filter documents by format"
            value={mimeFilter}
            onChange={(event) => {
              setMimeFilter(event.target.value);
              setOffset(0);
            }}
            className="flex h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
          >
            <option value="">All formats</option>
            {DOCUMENT_FORMAT_OPTIONS.map((opt) => (
              <option key={opt.mimeType} value={opt.mimeType}>
                {opt.label}
              </option>
            ))}
          </select>

          <select
            aria-label="Filter documents by status"
            value={statusFilter}
            onChange={(event) => {
              setStatusFilter(event.target.value as "" | DocumentStatus);
              setOffset(0);
            }}
            className="flex h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
          >
            <option value="">All statuses</option>
            <option value="pending">Pending</option>
            <option value="processing">Processing</option>
            <option value="extracted">Extracted</option>
            <option value="failed">Failed</option>
          </select>
        </div>

        {notice && (
          <div
            role="status"
            className="flex items-center justify-between gap-2 rounded-md border border-sky-500/30 bg-sky-500/10 px-3 py-2 text-xs text-sky-200"
          >
            <span>{notice}</span>
            <button
              type="button"
              aria-label="Dismiss document notice"
              onClick={() => setNotice(null)}
              className="rounded-sm p-0.5 text-sky-300 hover:text-sky-100"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {retryMutation.error && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
            <span>{formatSyncErrorMessage(retryMutation.error)}</span>
          </div>
        )}

        {docsQuery.isLoading ? (
          <div className="space-y-2" aria-label="Loading project documents">
            <Skeleton className="h-14 w-full rounded-md" />
            <Skeleton className="h-14 w-full rounded-md" />
          </div>
        ) : docsQuery.isError ? (
          <div
            role="alert"
            className="flex items-center justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
          >
            <span>Failed to load documents: {docsQuery.error.message}</span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => docsQuery.refetch()}
            >
              Retry
            </Button>
          </div>
        ) : docs.length === 0 ? (
          hasFilters ? (
            <EmptyState
              icon={BookOpen}
              title="No matching documentation sources"
              description="No uploaded documents match the current search or filters."
              action={
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    setSearch("");
                    setMimeFilter("");
                    setStatusFilter("");
                    setOffset(0);
                  }}
                >
                  Reset filters
                </Button>
              }
            />
          ) : (
            <EmptyState
              icon={BookOpen}
              title="No documentation uploaded yet"
              description={
                canModify
                  ? "Upload Markdown, PDF, DOCX, TXT, or RST files to extract text for this project."
                  : "Members, admins, or owners can upload documentation sources to this project."
              }
              action={
                canModify ? (
                  <Button type="button" size="sm" onClick={() => setUploadOpen(true)}>
                    <FileUp className="h-3.5 w-3.5" aria-hidden="true" />
                    Upload Document
                  </Button>
                ) : undefined
              }
            />
          )
        ) : (
          <div className="overflow-hidden rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Document</TableHead>
                  <TableHead>Format</TableHead>
                  <TableHead>Size</TableHead>
                  <TableHead>Version</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Uploaded</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {docs.map((doc) => {
                  const latestJob = latestJobByDocumentId.get(doc.id);
                  const canRetryDoc =
                    canModify &&
                    doc.status === "failed" &&
                    latestJob !== undefined &&
                    isRetryableIngestionStatus(latestJob.status);

                  return (
                    <TableRow key={doc.id}>
                      <TableCell>
                        <div className="min-w-0">
                          <p className="truncate text-xs font-medium text-[var(--text-primary)]">
                            {doc.title}
                          </p>
                          <p className="truncate font-mono text-[11px] text-[var(--text-muted)]">
                            {doc.filename}
                          </p>
                          {doc.status === "failed" && doc.error_message && (
                            <p className="mt-1 text-[11px] text-rose-300">
                              {doc.error_code ? `${doc.error_code}: ` : ""}
                              {doc.error_message}
                            </p>
                          )}
                        </div>
                      </TableCell>
                      <TableCell>
                        <Badge variant="secondary" className="text-[10px]">
                          {formatDocumentFormat(doc.mime_type, doc.filename)}
                        </Badge>
                      </TableCell>
                      <TableCell className="font-mono text-xs text-[var(--text-secondary)]">
                        {formatBytes(doc.file_size_bytes)}
                      </TableCell>
                      <TableCell className="font-mono text-xs text-[var(--text-secondary)]">
                        {doc.current_version
                          ? `v${doc.current_version.version_number}${
                              doc.current_version.line_count != null
                                ? ` · ${doc.current_version.line_count} lines`
                                : ""
                            }`
                          : "—"}
                      </TableCell>
                      <TableCell>
                        <DocumentStatusBadge status={doc.status} />
                      </TableCell>
                      <TableCell className="text-xs text-[var(--text-secondary)]">
                        {formatDateTime(doc.created_at)}
                      </TableCell>
                      <TableCell className="text-right">
                        <div className="inline-flex items-center gap-1">
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            aria-label={`Preview ${doc.title}`}
                            onClick={() => setPreviewDocId(doc.id)}
                          >
                            <Eye className="h-3.5 w-3.5" aria-hidden="true" />
                            Preview
                          </Button>
                          {canRetryDoc && (
                            <Button
                              type="button"
                              variant="outline"
                              size="sm"
                              aria-label={`Retry extraction for ${doc.title}`}
                              disabled={retryMutation.isPending && retryingDocId === doc.id}
                              onClick={() => handleRetryForDocument(doc.id)}
                            >
                              <RefreshCw
                                className={`h-3.5 w-3.5 ${
                                  retryMutation.isPending && retryingDocId === doc.id
                                    ? "animate-spin"
                                    : ""
                                }`}
                                aria-hidden="true"
                              />
                              Retry
                            </Button>
                          )}
                          {canModify && (
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              aria-label={`Delete ${doc.title}`}
                              className="text-rose-300 hover:bg-rose-500/10 hover:text-rose-200"
                              onClick={() => setDocToDelete(doc)}
                            >
                              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                              Delete
                            </Button>
                          )}
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>

            <div className="flex items-center justify-between border-t border-[var(--border-subtle)] px-4 py-2.5 text-xs text-[var(--text-secondary)]">
              <span>
                Showing {rangeStart}–{rangeEnd} of {total}{" "}
                {total === 1 ? "document" : "documents"}
              </span>
              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={offset === 0 || docsQuery.isFetching}
                  onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                >
                  Previous
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={offset + PAGE_SIZE >= total || docsQuery.isFetching}
                  onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                >
                  Next
                </Button>
              </div>
            </div>
          </div>
        )}
      </CardContent>

      {canModify && (
        <>
          <DocumentUploadDialog
            orgId={orgId}
            projectId={projectId}
            open={uploadOpen}
            onOpenChange={setUploadOpen}
            onUploaded={handleUploaded}
          />
          <DeleteDocumentDialog
            orgId={orgId}
            projectId={projectId}
            document={docToDelete}
            open={Boolean(docToDelete)}
            onOpenChange={(open) => {
              if (!open) setDocToDelete(null);
            }}
            onDeleted={handleDeleted}
          />
        </>
      )}

      <DocumentPreviewDialog
        orgId={orgId}
        projectId={projectId}
        documentId={previewDocId}
        open={Boolean(previewDocId)}
        onOpenChange={(open) => {
          if (!open) setPreviewDocId(null);
        }}
        canRetry={
          Boolean(
            canModify &&
              previewDocId &&
              latestJobByDocumentId.get(previewDocId) &&
              isRetryableIngestionStatus(latestJobByDocumentId.get(previewDocId)!.status),
          )
        }
        onRetryDocument={(docId) => handleRetryForDocument(docId)}
      />
    </Card>
  );
}
