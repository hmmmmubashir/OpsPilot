import { apiClient } from "@/services/apiClient";
import type {
  MCPTokenCreatedResponse,
  MCPTokenCreatePayload,
  MCPTokenListResponse,
  MCPTokenMetadata,
} from "@/types/mcpToken";

export function listProjectMcpTokens(
  orgId: string,
  projectId: string,
  signal?: AbortSignal,
): Promise<MCPTokenListResponse> {
  return apiClient.get<MCPTokenListResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/mcp-tokens`,
    { signal },
  );
}

export function createProjectMcpToken(
  orgId: string,
  projectId: string,
  payload: MCPTokenCreatePayload,
): Promise<MCPTokenCreatedResponse> {
  return apiClient.post<MCPTokenCreatedResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/mcp-tokens`,
    payload,
  );
}

export function revokeProjectMcpToken(
  orgId: string,
  projectId: string,
  tokenId: string,
): Promise<MCPTokenMetadata> {
  return apiClient.delete<MCPTokenMetadata>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/mcp-tokens/${tokenId}`,
  );
}
