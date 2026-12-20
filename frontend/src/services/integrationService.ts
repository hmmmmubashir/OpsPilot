import { apiClient } from "@/services/apiClient";
import type { GitHubAuthorizeResponse, Integration } from "@/types/integration";

export function listIntegrations(orgId: string, signal?: AbortSignal): Promise<Integration[]> {
  return apiClient.get<Integration[]>(`/api/v1/organizations/${orgId}/integrations`, {
    signal,
  });
}

export function authorizeGitHub(orgId: string): Promise<GitHubAuthorizeResponse> {
  return apiClient.post<GitHubAuthorizeResponse>(
    `/api/v1/organizations/${orgId}/integrations/github/authorize`,
  );
}

export function refreshIntegration(orgId: string, integrationId: string): Promise<Integration> {
  return apiClient.post<Integration>(
    `/api/v1/organizations/${orgId}/integrations/${integrationId}/refresh`,
  );
}

export function disconnectIntegration(orgId: string, integrationId: string): Promise<void> {
  return apiClient.delete<void>(`/api/v1/organizations/${orgId}/integrations/${integrationId}`);
}
