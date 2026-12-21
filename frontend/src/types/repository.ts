export type RepositoryIndexStatus = "pending" | "indexing" | "ready" | "failed";

export interface GitHubDiscoveredRepository {
  github_repo_id: number;
  owner_name: string;
  repo_name: string;
  full_name: string;
  default_branch: string;
  is_private: boolean;
  description: string | null;
  html_url: string;
}

export interface GitHubDiscoveredRepositoryListResponse {
  integration_id: string;
  items: GitHubDiscoveredRepository[];
  total: number;
  page: number;
  per_page: number;
}

export interface GitHubDiscoveredRepoParams {
  search?: string;
  page?: number;
  per_page?: number;
}

export interface RepositoryConnectPayload {
  integration_id: string;
  github_repo_id: number;
}

export interface Repository {
  id: string;
  organization_id: string;
  project_id: string;
  integration_id: string | null;
  connected_by_user_id: string | null;
  github_repo_id: number;
  owner_name: string;
  repo_name: string;
  full_name: string;
  default_branch: string;
  is_private: boolean;
  html_url: string;
  description: string | null;
  index_status: RepositoryIndexStatus;
  last_indexed_commit_sha?: string | null;
  last_error_message?: string | null;
  last_synced_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface RepositoryListResponse {
  items: Repository[];
  total: number;
  limit: number;
  offset: number;
}

export interface OrganizationRepositoryListParams {
  project_id?: string;
  integration_id?: string;
  status?: RepositoryIndexStatus;
  search?: string;
  limit?: number;
  offset?: number;
}

export interface ProjectRepositoryListParams {
  status?: RepositoryIndexStatus;
  search?: string;
  limit?: number;
  offset?: number;
}
