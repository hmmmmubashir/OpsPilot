import { AlertCircle, Clock, FileText, Lock, RefreshCw } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { DocumentStatusBadge } from "@/features/ingestion/DocumentStatusBadge";
import {
  formatBytes,
  formatDateTime,
  formatDocumentFormat,
  shortSha,
} from "@/features/ingestion/formatters";
import { useProjectDocumentDetail } from "@/hooks/useDocuments";
import { MAX_DOCUMENT_PREVIEW_CHARS } from "@/types/document";

interface DocumentPreviewDialogProps {
  orgId: string;
  projectId: string;
  documentId: string | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  canRetry?: boolean;
  onRetryDocument?: (documentId: string) => void;
}

export function DocumentPreviewDialog({
  orgId,
  projectId,
  documentId,
  open,
  onOpenChange,
  canRetry = false,
  onRetryDocument,
}: DocumentPreviewDialogProps) {
  const detailQuery = useProjectDocumentDetail(orgId, projectId, documentId, {
    includePreview: true,
    enabled: open && Boolean(documentId),
  });

  const doc = detailQuery.data;
  const version = doc?.current_version ?? null;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle className="flex flex-wrap items-center gap-2 pr-6">
            <FileText className="h-4 w-4 text-sky-400" aria-hidden="true" />
            <span className="truncate">{doc?.title ?? "Document Preview"}</span>
            {doc && <DocumentStatusBadge status={doc.status} />}
          </DialogTitle>
          <DialogDescription>
            {doc ? (
              <span className="font-mono text-[11px] text-[var(--text-muted)]">
                {doc.filename} · {formatDocumentFormat(doc.mime_type, doc.filename)} · Uploaded{" "}
                {formatDateTime(doc.created_at)}
              </span>
            ) : (
              "Loading extracted document metadata and safe preview..."
            )}
          </DialogDescription>
        </DialogHeader>

        {detailQuery.isLoading ? (
          <div className="mt-4 space-y-3" aria-label="Loading document preview">
            <Skeleton className="h-16 w-full rounded-md" />
            <Skeleton className="h-56 w-full rounded-md" />
          </div>
        ) : detailQuery.isError ? (
          <div
            role="alert"
            className="mt-4 flex items-center justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
          >
            <div className="flex items-start gap-2">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
              <span>Failed to load document preview: {detailQuery.error.message}</span>
            </div>
            <Button type="button" variant="outline" size="sm" onClick={() => detailQuery.refetch()}>
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              Retry
            </Button>
          </div>
        ) : doc ? (
          <div className="mt-4 space-y-4">
            <dl className="grid grid-cols-2 gap-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-xs sm:grid-cols-4">
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">File Size</dt>
                <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                  {formatBytes(doc.file_size_bytes)}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">Current Version</dt>
                <dd className="mt-0.5 flex items-center gap-1.5 font-mono text-[var(--text-primary)]">
                  {version ? `v${version.version_number}` : "Pending"}
                  {version?.is_pinned && (
                    <Badge variant="warning" className="gap-1 text-[10px]">
                      <Lock className="h-2.5 w-2.5" aria-hidden="true" />
                      Pinned
                    </Badge>
                  )}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">Extracted Size</dt>
                <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                  {version ? `${formatBytes(version.size_bytes)}` : "—"}
                  {version?.line_count != null ? ` · ${version.line_count} lines` : ""}
                  {version?.page_count != null ? ` · ${version.page_count} pages` : ""}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">Content Hash</dt>
                <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                  {shortSha(version?.content_hash)}
                </dd>
              </div>
            </dl>

            {doc.status === "failed" ? (
              <div
                role="alert"
                className="flex flex-col justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200 sm:flex-row sm:items-center"
              >
                <div className="flex items-start gap-2.5">
                  <AlertCircle
                    className="mt-0.5 h-4 w-4 shrink-0 text-rose-400"
                    aria-hidden="true"
                  />
                  <div>
                    <p className="font-semibold text-rose-100">
                      Text extraction failed
                      {doc.error_code ? ` (${doc.error_code})` : ""}
                    </p>
                    <p className="mt-1 text-rose-200/90">
                      {doc.error_message ||
                        "Unable to extract readable text from this uploaded file."}
                    </p>
                  </div>
                </div>
                {canRetry && onRetryDocument && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => onRetryDocument(doc.id)}
                  >
                    <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                    Retry Extraction
                  </Button>
                )}
              </div>
            ) : doc.status === "pending" || doc.status === "processing" ? (
              <div className="flex items-center gap-2.5 rounded-md border border-sky-500/30 bg-sky-500/10 px-4 py-3 text-xs text-sky-200">
                <Clock className="h-4 w-4 shrink-0 text-sky-400" aria-hidden="true" />
                <span>
                  Extraction is currently {doc.status}. This preview will update automatically once
                  text extraction finishes.
                </span>
              </div>
            ) : doc.preview !== null && doc.preview !== undefined && doc.preview.length > 0 ? (
              <div className="space-y-2">
                {doc.preview_truncated && (
                  <div className="flex items-center justify-between gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
                    <span>
                      Preview truncated to the first{" "}
                      <span className="font-mono font-medium">
                        {MAX_DOCUMENT_PREVIEW_CHARS.toLocaleString()}
                      </span>{" "}
                      characters of extracted text.
                    </span>
                    <Badge variant="warning" className="text-[10px]">
                      Truncated
                    </Badge>
                  </div>
                )}

                <pre
                  aria-label="Extracted document preview"
                  className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-4 font-mono text-xs leading-relaxed text-[var(--text-primary)]"
                >
                  {doc.preview}
                </pre>
              </div>
            ) : (
              <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-6 text-center text-xs text-[var(--text-muted)]">
                No extracted text content is available to preview for this document.
              </div>
            )}
          </div>
        ) : null}

        <DialogFooter>
          <Button type="button" variant="outline" size="sm" onClick={() => onOpenChange(false)}>
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
