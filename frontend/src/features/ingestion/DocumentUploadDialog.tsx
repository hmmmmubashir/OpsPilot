import { useRef, useState } from "react";
import { AlertCircle, CheckCircle2, FileText, Loader2, Upload, X } from "lucide-react";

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
import { Input } from "@/components/ui/input";
import {
  formatBytes,
  formatSyncErrorMessage,
  getFileExtension,
} from "@/features/ingestion/formatters";
import { useUploadDocument } from "@/hooks/useDocuments";
import { ApiClientError } from "@/types/api";
import {
  MAX_DOCUMENT_UPLOAD_BYTES,
  SUPPORTED_DOCUMENT_EXTENSIONS,
  type DocumentUploadResponse,
} from "@/types/document";

interface DocumentUploadDialogProps {
  orgId: string;
  projectId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onUploaded?: (response: DocumentUploadResponse) => void;
}

const ACCEPT_EXTENSIONS = SUPPORTED_DOCUMENT_EXTENSIONS.join(",");
const SUPPORTED_SET = new Set<string>(SUPPORTED_DOCUMENT_EXTENSIONS);

function validateClientSelection(file: File): string | null {
  if (file.size <= 0) {
    return "Selected file is empty. Upload a valid PDF, DOCX, Markdown, TXT, or RST file.";
  }
  if (file.size > MAX_DOCUMENT_UPLOAD_BYTES) {
    return `File exceeds the ${formatBytes(MAX_DOCUMENT_UPLOAD_BYTES)} maximum upload size.`;
  }
  const ext = getFileExtension(file.name);
  if (!ext || !SUPPORTED_SET.has(ext)) {
    return `Unsupported file type (${ext || "no extension"}). Supported formats: PDF, DOCX, Markdown, TXT, RST.`;
  }
  return null;
}

function getUploadErrorMessage(error: unknown): string {
  if (error instanceof ApiClientError) {
    if (error.status === 409) {
      return error.message || "An identical document file has already been uploaded to this project.";
    }
    if (error.status === 413) {
      return error.message || `Uploaded file exceeds the ${formatBytes(MAX_DOCUMENT_UPLOAD_BYTES)} limit.`;
    }
    if (error.status === 415 || error.status === 422) {
      return error.message || "File validation failed on the server.";
    }
    return formatSyncErrorMessage(error, "Document upload failed. Please try again.");
  }
  return formatSyncErrorMessage(error, "Document upload failed. Please try again.");
}

export function DocumentUploadDialog({
  orgId,
  projectId,
  open,
  onOpenChange,
  onUploaded,
}: DocumentUploadDialogProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const uploadMutation = useUploadDocument(orgId, projectId);

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [isDragging, setIsDragging] = useState(false);
  const [clientError, setClientError] = useState<string | null>(null);
  const [lastUploaded, setLastUploaded] = useState<DocumentUploadResponse | null>(null);

  function resetForm() {
    setSelectedFile(null);
    setTitle("");
    setClientError(null);
    setLastUploaded(null);
    uploadMutation.reset();
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  }

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      resetForm();
    }
    onOpenChange(nextOpen);
  }

  function handleSelectFile(file: File | null) {
    setLastUploaded(null);
    uploadMutation.reset();
    if (!file) {
      setSelectedFile(null);
      setClientError(null);
      return;
    }
    setSelectedFile(file);
    setClientError(validateClientSelection(file));
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!selectedFile) {
      setClientError("Select a technical document file to upload.");
      return;
    }
    const validationError = validateClientSelection(selectedFile);
    if (validationError) {
      setClientError(validationError);
      return;
    }

    setClientError(null);
    try {
      const result = await uploadMutation.mutateAsync({
        file: selectedFile,
        title: title.trim() || undefined,
      });
      setLastUploaded(result);
      onUploaded?.(result);
      setSelectedFile(null);
      setTitle("");
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      onOpenChange(false);
    } catch {
      // Displayed via uploadMutation.error
    }
  }

  const serverError = uploadMutation.error ? getUploadErrorMessage(uploadMutation.error) : null;
  const activeError = clientError ?? serverError;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Upload Technical Documentation</DialogTitle>
          <DialogDescription>
            Attach architecture specs, runbooks, or operational docs for asynchronous text
            extraction. Maximum upload size is{" "}
            <span className="font-mono font-medium text-[var(--text-primary)]">
              {formatBytes(MAX_DOCUMENT_UPLOAD_BYTES)}
            </span>
            .
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="mt-4 space-y-4">
          <div
            onDragOver={(event) => {
              event.preventDefault();
              setIsDragging(true);
            }}
            onDragLeave={(event) => {
              event.preventDefault();
              setIsDragging(false);
            }}
            onDrop={(event) => {
              event.preventDefault();
              setIsDragging(false);
              const droppedFile = event.dataTransfer.files?.[0] ?? null;
              handleSelectFile(droppedFile);
            }}
            className={`rounded-lg border border-dashed p-5 text-center transition-colors ${
              isDragging
                ? "border-[var(--accent-primary)] bg-sky-500/10"
                : "border-[var(--border-strong)] bg-[var(--bg-canvas)] hover:border-sky-500/50"
            }`}
          >
            <input
              ref={fileInputRef}
              id="document-upload-file"
              aria-label="Select documentation file"
              type="file"
              accept={ACCEPT_EXTENSIONS}
              className="sr-only"
              onChange={(event) => {
                const chosen = event.target.files?.[0] ?? null;
                handleSelectFile(chosen);
              }}
            />

            <Upload
              className="mx-auto h-7 w-7 text-[var(--text-muted)]"
              aria-hidden="true"
            />
            <p className="mt-2 text-xs font-medium text-[var(--text-primary)]">
              Drag & drop a document here, or{" "}
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                className="text-sky-400 underline-offset-2 hover:text-sky-300 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
              >
                browse files
              </button>
            </p>
            <p className="mt-1 text-[11px] text-[var(--text-muted)]">
              Supported: PDF, DOCX, Markdown (.md/.markdown/.mdx), TXT, RST · Up to{" "}
              {formatBytes(MAX_DOCUMENT_UPLOAD_BYTES)}
            </p>
          </div>

          {selectedFile && (
            <div className="flex items-center justify-between gap-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2.5">
              <div className="flex min-w-0 items-center gap-2.5">
                <FileText className="h-4 w-4 shrink-0 text-sky-400" aria-hidden="true" />
                <div className="min-w-0">
                  <p className="truncate font-mono text-xs font-medium text-[var(--text-primary)]">
                    {selectedFile.name}
                  </p>
                  <p className="text-[11px] text-[var(--text-muted)]">
                    {formatBytes(selectedFile.size)}
                    {getFileExtension(selectedFile.name) && (
                      <>
                        {" "}
                        ·{" "}
                        <span className="uppercase">
                          {getFileExtension(selectedFile.name).slice(1)}
                        </span>
                      </>
                    )}
                  </p>
                </div>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-label="Clear selected file"
                disabled={uploadMutation.isPending}
                onClick={() => handleSelectFile(null)}
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </Button>
            </div>
          )}

          <div className="space-y-1.5">
            <label
              htmlFor="document-upload-title"
              className="block text-xs font-medium text-[var(--text-secondary)]"
            >
              Document title <span className="text-[var(--text-muted)]">(optional)</span>
            </label>
            <Input
              id="document-upload-title"
              placeholder="e.g. Incident Runbook — Redis Failover"
              maxLength={512}
              value={title}
              disabled={uploadMutation.isPending}
              onChange={(event) => setTitle(event.target.value)}
            />
          </div>

          {uploadMutation.isPending && (
            <div
              role="status"
              className="flex items-center gap-2.5 rounded-md border border-sky-500/30 bg-sky-500/10 px-3 py-2.5 text-xs text-sky-200"
            >
              <Loader2 className="h-4 w-4 shrink-0 animate-spin text-sky-400" aria-hidden="true" />
              <span>Uploading document and queuing background extraction...</span>
            </div>
          )}

          {lastUploaded && !uploadMutation.isPending && (
            <div
              role="status"
              className="flex items-center gap-2 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2.5 text-xs text-emerald-200"
            >
              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" aria-hidden="true" />
              <span>
                Queued extraction for <span className="font-medium">{lastUploaded.document.title}</span>.
              </span>
            </div>
          )}

          {activeError && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
              <span>{activeError}</span>
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--text-muted)]">
            <span>Server validates magic bytes, structure, and SHA-256 duplicates.</span>
            <Badge variant="secondary" className="font-mono text-[10px]">
              multipart/form-data
            </Badge>
          </div>

          <DialogFooter>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={uploadMutation.isPending}
              onClick={() => handleOpenChange(false)}
            >
              Cancel
            </Button>
            <Button
              type="submit"
              size="sm"
              disabled={!selectedFile || Boolean(clientError) || uploadMutation.isPending}
            >
              {uploadMutation.isPending ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                  Uploading...
                </>
              ) : (
                <>
                  <Upload className="h-3.5 w-3.5" aria-hidden="true" />
                  Upload Document
                </>
              )}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
