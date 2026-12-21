import { ApiClientError } from "@/types/api";
import { DOCUMENT_FORMAT_OPTIONS } from "@/types/document";

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) {
    return "—";
  }
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  const kb = bytes / 1024;
  if (kb < 1024) {
    return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`;
  }
  const mb = kb / 1024;
  if (mb < 1024) {
    return `${mb < 10 ? mb.toFixed(1) : mb.toFixed(1)} MB`;
  }
  const gb = mb / 1024;
  return `${gb.toFixed(2)} GB`;
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "—";
  return parsed.toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

export function shortSha(sha: string | null | undefined): string {
  if (!sha) return "—";
  return sha.slice(0, 7);
}

const FORMAT_LABELS_BY_MIME: Record<string, string> = {
  "application/pdf": "PDF",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "DOCX",
  "text/markdown": "Markdown",
  "text/plain": "TXT",
  "text/x-rst": "RST",
};

export function formatDocumentFormat(mimeType: string, filename?: string): string {
  if (FORMAT_LABELS_BY_MIME[mimeType]) {
    return FORMAT_LABELS_BY_MIME[mimeType];
  }
  const matchedOption = DOCUMENT_FORMAT_OPTIONS.find((opt) => opt.mimeType === mimeType);
  if (matchedOption) {
    return matchedOption.label;
  }
  if (filename && filename.includes(".")) {
    return filename.split(".").pop()?.toUpperCase() || mimeType;
  }
  return mimeType;
}

export function getFileExtension(filename: string): string {
  const lastDot = filename.lastIndexOf(".");
  if (lastDot < 0) return "";
  return filename.slice(lastDot).toLowerCase();
}

export function formatSyncErrorMessage(
  error: unknown,
  fallback = "Unable to start synchronization. Please try again.",
): string {
  if (error instanceof ApiClientError) {
    if (error.status === 403) {
      return "You do not have permission to synchronize or retry ingestion jobs in this organization.";
    }
    if (error.status === 429) {
      return "Rate limit reached. Please wait a moment before starting another synchronization.";
    }
    if (error.status === 409) {
      return error.message;
    }
    if (error.status >= 500) {
      return error.message || "Upstream service error occurred. Please retry shortly.";
    }
    return error.message || fallback;
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}
