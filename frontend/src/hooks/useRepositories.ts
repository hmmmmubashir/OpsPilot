import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { integrationKeys } from "@/hooks/useIntegrations";
import * as repositoryService from "@/services/repositoryService";
import type {
  GitHubDiscoveredRepoParams,
  GitHubDiscoveredRepositoryListResponse,
  OrganizationRepositoryListParams,
  ProjectRepositoryListParams,
  Repository,
  RepositoryConnectPayload,
  RepositoryListResponse,
} from "@/types/repository";

export const repositoryKeys = {
  orgAll: (orgId: string) => ["organizations", orgId, "repositories"] as const,
  orgList: (orgId: string, params: OrganizationRepositoryListParams) =>
    ["organizations", orgId, "repositories", params] as const,
  projectAll: (orgId: string, projectId: string) =>
    ["organizations", orgId, "projects", projectId, "repositories"] as const,
  projectList: (orgId: string, projectId: string, params: ProjectRepositoryListParams) =>
    ["organizations", orgId, "projects", projectId, "repositories", params] as const,
};

export function useInstallationRepositories(
  orgId: string | null,
  integrationId: string | null,
  params: GitHubDiscoveredRepoParams = {},
  enabled = true,
) {
  return useQuery<GitHubDiscoveredRepositoryListResponse, Error>({
    queryKey: integrationKeys.repositories(
      orgId ?? "none",
      integrationId ?? "none",
      params as Record<string, unknown>,
    ),
    queryFn: ({ signal }) =>
      repositoryService.discoverInstallationRepositories(
        orgId!,
        integrationId!,
        params,
        signal,
      ),
    enabled: Boolean(orgId && integrationId && enabled),
    retry: false,
    staleTime: 15_000,
  });
}

export function useOrganizationRepositories(
  orgId: string | null,
  params: OrganizationRepositoryListParams = {},
) {
  return useQuery<RepositoryListResponse, Error>({
    queryKey: repositoryKeys.orgList(orgId ?? "none", params),
    queryFn: ({ signal }) =>
      repositoryService.listOrganizationRepositories(orgId!, params, signal),
    enabled: Boolean(orgId),
    staleTime: 15_000,
  });
}

export function useProjectRepositories(
  orgId: string | null,
  projectId: string | undefined,
  params: ProjectRepositoryListParams = {},
) {
  return useQuery<RepositoryListResponse, Error>({
    queryKey: repositoryKeys.projectList(orgId ?? "none", projectId ?? "none", params),
    queryFn: ({ signal }) =>
      repositoryService.listProjectRepositories(orgId!, projectId!, params, signal),
    enabled: Boolean(orgId && projectId),
    staleTime: 15_000,
  });
}

export function useConnectRepository(orgId: string, projectId: string) {
  const queryClient = useQueryClient();

  return useMutation<Repository, Error, RepositoryConnectPayload>({
    mutationFn: (payload) =>
      repositoryService.connectRepositoryToProject(orgId, projectId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: repositoryKeys.orgAll(orgId) });
      queryClient.invalidateQueries({
        queryKey: repositoryKeys.projectAll(orgId, projectId),
      });
      queryClient.invalidateQueries({ queryKey: integrationKeys.all(orgId) });
    },
    onError: (_, payload) => {
      // Upstream revoked/suspended errors update integration status in PostgreSQL.
      queryClient.invalidateQueries({ queryKey: integrationKeys.all(orgId) });
      queryClient.invalidateQueries({
        queryKey: integrationKeys.repositoriesBase(orgId, payload.integration_id),
      });
    },
  });
}

export function useRemoveRepository(orgId: string, projectId: string) {
  const queryClient = useQueryClient();

  return useMutation<void, Error, string>({
    mutationFn: (repoId) =>
      repositoryService.removeRepositoryFromProject(orgId, projectId, repoId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: repositoryKeys.orgAll(orgId) });
      queryClient.invalidateQueries({
        queryKey: repositoryKeys.projectAll(orgId, projectId),
      });
      queryClient.invalidateQueries({ queryKey: integrationKeys.all(orgId) });
    },
  });
}
