export type MCPReadScope = "knowledge:read" | "oske:read" | "investigations:read";

export interface MCPTokenCreatePayload {
  name: string;
  expires_in_days: number;
  scopes?: MCPReadScope[];
}

export interface MCPTokenMetadata {
  id: string;
  user_id: string;
  organization_id: string;
  project_id: string;
  name: string;
  token_prefix: string;
  scopes: string[];
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
  last_used_at: string | null;
  is_active: boolean;
}

export interface MCPTokenCreatedResponse extends MCPTokenMetadata {
  token: string;
}

export interface MCPTokenListResponse {
  items: MCPTokenMetadata[];
  total: number;
}
