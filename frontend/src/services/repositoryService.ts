import { apiClient } from "@/services/apiClient";
import type {
  GitHubDiscoveredRepoParams,
  GitHubDiscoveredRepositoryListResponse,
  OrganizationRepositoryListParams,
  ProjectRepositoryListParams,
  Repository,
  RepositoryConnectPayload,
  RepositoryListResponse,
} from "@/types/repository";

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

export function discoverInstallationRepositories(
  orgId: string,
  integrationId: string,
  params: GitHubDiscoveredRepoParams = {},
  signal?: AbortSignal,
): Promise<GitHubDiscoveredRepositoryListResponse> {
  const query = buildQuery({
    search: params.search,
    page: params.page,
    per_page: params.per_page,
  });
  return apiClient.get<GitHubDiscoveredRepositoryListResponse>(
    `/api/v1/organizations/${orgId}/integrations/${integrationId}/repositories${query}`,
    { signal },
  );
}

export function listOrganizationRepositories(
  orgId: string,
  params: OrganizationRepositoryListParams = {},
  signal?: AbortSignal,
): Promise<RepositoryListResponse> {
  const query = buildQuery({
    project_id: params.project_id,
    integration_id: params.integration_id,
    status: params.status,
    search: params.search,
    limit: params.limit,
    offset: params.offset,
  });
  return apiClient.get<RepositoryListResponse>(
    `/api/v1/organizations/${orgId}/repositories${query}`,
    { signal },
  );
}

export function listProjectRepositories(
  orgId: string,
  projectId: string,
  params: ProjectRepositoryListParams = {},
  signal?: AbortSignal,
): Promise<RepositoryListResponse> {
  const query = buildQuery({
    status: params.status,
    search: params.search,
    limit: params.limit,
    offset: params.offset,
  });
  return apiClient.get<RepositoryListResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/repositories${query}`,
    { signal },
  );
}

export function connectRepositoryToProject(
  orgId: string,
  projectId: string,
  payload: RepositoryConnectPayload,
): Promise<Repository> {
  return apiClient.post<Repository>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/repositories`,
    payload,
  );
}

export function removeRepositoryFromProject(
  orgId: string,
  projectId: string,
  repoId: string,
): Promise<void> {
  return apiClient.delete<void>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/repositories/${repoId}`,
  );
}
