import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import * as mcpTokenService from "@/services/mcpTokenService";
import type {
  MCPTokenCreatedResponse,
  MCPTokenCreatePayload,
  MCPTokenListResponse,
  MCPTokenMetadata,
} from "@/types/mcpToken";

export const mcpTokenKeys = {
  list: (orgId: string, projectId: string) =>
    ["organizations", orgId, "projects", projectId, "mcp-tokens"] as const,
};

export function useProjectMcpTokens(
  orgId: string | null,
  projectId: string | undefined,
) {
  return useQuery<MCPTokenListResponse, Error>({
    queryKey: mcpTokenKeys.list(orgId ?? "none", projectId ?? "none"),
    queryFn: ({ signal }) => mcpTokenService.listProjectMcpTokens(orgId!, projectId!, signal),
    enabled: Boolean(orgId && projectId),
    staleTime: 10_000,
  });
}

export function useCreateProjectMcpToken(orgId: string, projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<MCPTokenCreatedResponse, Error, MCPTokenCreatePayload>({
    mutationFn: (payload) => mcpTokenService.createProjectMcpToken(orgId, projectId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: mcpTokenKeys.list(orgId, projectId),
      });
    },
  });
}

export function useRevokeProjectMcpToken(orgId: string, projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<MCPTokenMetadata, Error, string>({
    mutationFn: (tokenId) => mcpTokenService.revokeProjectMcpToken(orgId, projectId, tokenId),
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: mcpTokenKeys.list(orgId, projectId),
      });
    },
  });
}
