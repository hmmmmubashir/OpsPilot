import { apiClient } from "@/services/apiClient";
import type {
  Project,
  ProjectCreatePayload,
  ProjectListParams,
  ProjectListResponse,
  ProjectUpdatePayload,
} from "@/types/project";

export function listProjects(
  orgId: string,
  params: ProjectListParams = {},
  signal?: AbortSignal,
): Promise<ProjectListResponse> {
  const searchParams = new URLSearchParams();
  if (params.status) {
    searchParams.set("status", params.status);
  }
  if (params.search && params.search.trim()) {
    searchParams.set("search", params.search.trim());
  }
  if (params.limit !== undefined) {
    searchParams.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    searchParams.set("offset", String(params.offset));
  }
  const queryString = searchParams.toString();
  const path = queryString
    ? `/api/v1/organizations/${orgId}/projects?${queryString}`
    : `/api/v1/organizations/${orgId}/projects`;

  return apiClient.get<ProjectListResponse>(path, { signal });
}

export function createProject(orgId: string, payload: ProjectCreatePayload): Promise<Project> {
  return apiClient.post<Project>(`/api/v1/organizations/${orgId}/projects`, payload);
}

export function getProject(
  orgId: string,
  projectId: string,
  signal?: AbortSignal,
): Promise<Project> {
  return apiClient.get<Project>(`/api/v1/organizations/${orgId}/projects/${projectId}`, { signal });
}

export function updateProject(
  orgId: string,
  projectId: string,
  payload: ProjectUpdatePayload,
): Promise<Project> {
  return apiClient.patch<Project>(`/api/v1/organizations/${orgId}/projects/${projectId}`, payload);
}

export function deleteProject(orgId: string, projectId: string): Promise<void> {
  return apiClient.delete<void>(`/api/v1/organizations/${orgId}/projects/${projectId}`);
}
