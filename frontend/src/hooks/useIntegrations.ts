import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import * as integrationService from "@/services/integrationService";
import type { GitHubAuthorizeResponse, Integration } from "@/types/integration";

export const integrationKeys = {
  all: (orgId: string) => ["organizations", orgId, "integrations"] as const,
  repositories: (orgId: string, integrationId: string, params: Record<string, unknown> = {}) =>
    ["organizations", orgId, "integrations", integrationId, "repositories", params] as const,
  repositoriesBase: (orgId: string, integrationId: string) =>
    ["organizations", orgId, "integrations", integrationId, "repositories"] as const,
};

export function useIntegrations(orgId: string | null) {
  return useQuery<Integration[], Error>({
    queryKey: integrationKeys.all(orgId ?? "none"),
    queryFn: ({ signal }) => integrationService.listIntegrations(orgId!, signal),
    enabled: Boolean(orgId),
    staleTime: 20_000,
  });
}

export function useAuthorizeGitHub(orgId: string) {
  return useMutation<GitHubAuthorizeResponse, Error, void>({
    mutationFn: () => integrationService.authorizeGitHub(orgId),
  });
}

export function useRefreshIntegration(orgId: string) {
  const queryClient = useQueryClient();

  return useMutation<Integration, Error, string>({
    mutationFn: (integrationId) => integrationService.refreshIntegration(orgId, integrationId),
    onSuccess: (_, integrationId) => {
      queryClient.invalidateQueries({ queryKey: integrationKeys.all(orgId) });
      queryClient.invalidateQueries({
        queryKey: integrationKeys.repositoriesBase(orgId, integrationId),
      });
    },
    onError: (_, integrationId) => {
      // Errors such as revoked/suspended update status in PostgreSQL; keep UI in sync.
      queryClient.invalidateQueries({ queryKey: integrationKeys.all(orgId) });
      queryClient.invalidateQueries({
        queryKey: integrationKeys.repositoriesBase(orgId, integrationId),
      });
    },
  });
}

export function useDisconnectIntegration(orgId: string) {
  const queryClient = useQueryClient();

  return useMutation<void, Error, string>({
    mutationFn: (integrationId) => integrationService.disconnectIntegration(orgId, integrationId),
    onSuccess: (_, integrationId) => {
      queryClient.removeQueries({
        queryKey: integrationKeys.repositoriesBase(orgId, integrationId),
      });
      queryClient.invalidateQueries({ queryKey: integrationKeys.all(orgId) });
      queryClient.invalidateQueries({ queryKey: ["organizations", orgId, "repositories"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", orgId, "projects"] });
    },
  });
}
