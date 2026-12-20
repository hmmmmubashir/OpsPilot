export type IntegrationProvider = "github";

export type IntegrationStatus = "active" | "suspended" | "revoked" | "error";

export interface Integration {
  id: string;
  organization_id: string;
  provider: IntegrationProvider;
  installation_id: number;
  external_account_id: number;
  external_account_login: string;
  external_account_type: "User" | "Organization";
  repository_selection: "all" | "selected";
  permissions: Record<string, string>;
  status: IntegrationStatus;
  last_validated_at: string | null;
  repository_count: number;
  created_at: string;
  updated_at: string;
}

export interface GitHubAuthorizeResponse {
  authorize_url: string;
}
