import { apiClient } from "@/services/apiClient";
import type {
  IngestionJob,
  IngestionJobListResponse,
  ProjectIngestionJobListParams,
  RepositorySyncJobListParams,
  RepositorySyncRequest,
  SyncedRepositoryFileListParams,
  SyncedRepositoryFileListResponse,
} from "@/types/ingestion";

function buildQuery(entries: Record<string, string | number | undefined>): string {
  const searchParams = new URLSearchParams();
  for (const [key, value] of Object.entries(entries)) {
    if (value !== undefined && value !== "") {
      searchParams.set(key, String(value));
    }
  }
  const qs = searchParams.toString();
  return qs ? `?${qs}` : "";
}

export function triggerRepositorySync(
  orgId: string,
  projectId: string,
  repoId: string,
  payload: RepositorySyncRequest = { force: false },
): Promise<IngestionJob> {
  return apiClient.post<IngestionJob>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/repositories/${repoId}/sync`,
    payload,
  );
}

export function listRepositorySyncJobs(
  orgId: string,
  projectId: string,
  repoId: string,
  params: RepositorySyncJobListParams = {},
  signal?: AbortSignal,
): Promise<IngestionJobListResponse> {
  const query = buildQuery({
    status: params.status,
    limit: params.limit,
    offset: params.offset,
  });
  return apiClient.get<IngestionJobListResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/repositories/${repoId}/jobs${query}`,
    { signal },
  );
}

export function getRepositorySyncJob(
  orgId: string,
  projectId: string,
  repoId: string,
  jobId: string,
  signal?: AbortSignal,
): Promise<IngestionJob> {
  return apiClient.get<IngestionJob>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/repositories/${repoId}/jobs/${jobId}`,
    { signal },
  );
}

export function listSyncedRepositoryFiles(
  orgId: string,
  projectId: string,
  repoId: string,
  params: SyncedRepositoryFileListParams = {},
  signal?: AbortSignal,
): Promise<SyncedRepositoryFileListResponse> {
  const query = buildQuery({
    status: params.status,
    search: params.search,
    limit: params.limit,
    offset: params.offset,
  });
  return apiClient.get<SyncedRepositoryFileListResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/repositories/${repoId}/files${query}`,
    { signal },
  );
}

export function listProjectIngestionJobs(
  orgId: string,
  projectId: string,
  params: ProjectIngestionJobListParams = {},
  signal?: AbortSignal,
): Promise<IngestionJobListResponse> {
  const query = buildQuery({
    job_type: params.job_type,
    status: params.status,
    repository_id: params.repository_id,
    document_id: params.document_id,
    limit: params.limit,
    offset: params.offset,
  });
  return apiClient.get<IngestionJobListResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/ingestion-jobs${query}`,
    { signal },
  );
}

export function getProjectIngestionJob(
  orgId: string,
  projectId: string,
  jobId: string,
  signal?: AbortSignal,
): Promise<IngestionJob> {
  return apiClient.get<IngestionJob>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/ingestion-jobs/${jobId}`,
    { signal },
  );
}

export function retryProjectIngestionJob(
  orgId: string,
  projectId: string,
  jobId: string,
): Promise<IngestionJob> {
  return apiClient.post<IngestionJob>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/ingestion-jobs/${jobId}/retry`,
  );
}
