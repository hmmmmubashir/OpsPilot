import type { IngestionJob } from "@/types/ingestion";

export type DocumentSourceType = "repo_file" | "uploaded_doc";

export type DocumentStatus =
  | "pending"
  | "processing"
  | "extracted"
  | "indexed"
  | "deleted"
  | "failed";

export const MAX_DOCUMENT_UPLOAD_BYTES = 10 * 1024 * 1024; // Aligned with backend 10 MiB default
export const MAX_DOCUMENT_PREVIEW_CHARS = 4000;

export const SUPPORTED_DOCUMENT_EXTENSIONS = [
  ".pdf",
  ".docx",
  ".md",
  ".markdown",
  ".mdx",
  ".txt",
  ".rst",
] as const;

export const DOCUMENT_FORMAT_OPTIONS: ReadonlyArray<{
  label: string;
  mimeType: string;
}> = [
  { label: "PDF (.pdf)", mimeType: "application/pdf" },
  {
    label: "DOCX (.docx)",
    mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  },
  { label: "Markdown (.md)", mimeType: "text/markdown" },
  { label: "Plaintext (.txt)", mimeType: "text/plain" },
  { label: "reStructuredText (.rst)", mimeType: "text/x-rst" },
];

export interface DocumentVersion {
  id: string;
  version_number: number;
  content_hash: string;
  git_blob_sha: string | null;
  commit_sha: string | null;
  last_seen_commit_sha: string | null;
  size_bytes: number;
  line_count: number | null;
  page_count: number | null;
  is_pinned: boolean;
  created_at: string;
}

export interface ProjectDocument {
  id: string;
  organization_id: string;
  project_id: string;
  repository_id: string | null;
  source_type: DocumentSourceType;
  title: string;
  filename: string;
  mime_type: string;
  language: string | null;
  file_size_bytes: number | null;
  raw_file_sha256: string | null;
  status: DocumentStatus;
  last_commit_sha: string | null;
  error_code: string | null;
  error_message: string | null;
  created_by_user_id: string | null;
  created_at: string;
  updated_at: string;
  current_version: DocumentVersion | null;
}

export interface DocumentDetail extends ProjectDocument {
  preview: string | null;
  preview_truncated: boolean;
}

export interface DocumentListResponse {
  items: ProjectDocument[];
  total: number;
  limit: number;
  offset: number;
}

export interface DocumentUploadResponse {
  document: ProjectDocument;
  ingestion_job: IngestionJob;
}

export interface ProjectDocumentListParams {
  source_type?: DocumentSourceType;
  status?: DocumentStatus;
  mime_type?: string;
  search?: string;
  limit?: number;
  offset?: number;
}

export interface DocumentUploadPayload {
  file: File;
  title?: string;
}
