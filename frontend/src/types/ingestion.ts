export type IngestionJobType =
  | "repo_sync"
  | "doc_extract"
  | "knowledge_index"
  | "code_analysis"
  | "investigation";

export type IngestionJobStatus =
  | "queued"
  | "running"
  | "completed"
  | "partial"
  | "failed"
  | "cancelled";

export const ACTIVE_INGESTION_STATUSES: ReadonlySet<IngestionJobStatus> = new Set([
  "queued",
  "running",
]);

export const TERMINAL_INGESTION_STATUSES: ReadonlySet<IngestionJobStatus> = new Set([
  "completed",
  "partial",
  "failed",
  "cancelled",
]);

export const RETRYABLE_INGESTION_STATUSES: ReadonlySet<IngestionJobStatus> = new Set([
  "failed",
  "partial",
]);

export function isActiveIngestionStatus(status: IngestionJobStatus): boolean {
  return ACTIVE_INGESTION_STATUSES.has(status);
}

export function isTerminalIngestionStatus(status: IngestionJobStatus): boolean {
  return TERMINAL_INGESTION_STATUSES.has(status);
}

export function isRetryableIngestionStatus(status: IngestionJobStatus): boolean {
  return RETRYABLE_INGESTION_STATUSES.has(status);
}

export interface RepositorySyncRequest {
  force?: boolean;
}

export interface IngestionJob {
  id: string;
  organization_id: string;
  project_id: string;
  repository_id: string | null;
  document_id: string | null;
  job_type: IngestionJobType;
  status: IngestionJobStatus;
  target_commit_sha: string | null;
  force_sync: boolean;
  total_items: number;
  processed_items: number;
  skipped_items: number;
  failed_items: number;
  attempt_count: number;
  max_attempts: number;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  updated_at: string;
}

export interface IngestionJobListResponse {
  items: IngestionJob[];
  total: number;
  limit: number;
  offset: number;
}

export interface RepositorySyncJobListParams {
  status?: IngestionJobStatus;
  limit?: number;
  offset?: number;
}

export interface ProjectIngestionJobListParams {
  job_type?: IngestionJobType;
  status?: IngestionJobStatus;
  repository_id?: string;
  document_id?: string;
  limit?: number;
  offset?: number;
}

export type SyncedFileStatus =
  | "pending"
  | "processing"
  | "extracted"
  | "indexed"
  | "deleted"
  | "failed";

export interface SyncedFileVersion {
  id: string;
  version_number: number;
  content_hash: string;
  git_blob_sha: string | null;
  commit_sha: string | null;
  last_seen_commit_sha: string | null;
  size_bytes: number;
  line_count: number | null;
  is_pinned: boolean;
  created_at: string;
}

export interface SyncedRepositoryFile {
  id: string;
  organization_id: string;
  project_id: string;
  repository_id: string;
  file_path: string;
  title: string;
  mime_type: string;
  language: string | null;
  status: SyncedFileStatus;
  last_commit_sha: string | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
  current_version: SyncedFileVersion | null;
}

export interface SyncedRepositoryFileListResponse {
  items: SyncedRepositoryFile[];
  total: number;
  limit: number;
  offset: number;
}

export interface SyncedRepositoryFileListParams {
  status?: SyncedFileStatus;
  search?: string;
  limit?: number;
  offset?: number;
}
