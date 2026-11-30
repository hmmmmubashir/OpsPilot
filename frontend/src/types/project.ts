export type ProjectStatus = "active" | "archived";

export interface Project {
  id: string;
  organization_id: string;
  name: string;
  slug: string;
  description: string | null;
  status: ProjectStatus;
  created_at: string;
  updated_at: string;
}

export interface ProjectListResponse {
  items: Project[];
  total: number;
  limit: number;
  offset: number;
}

export interface ProjectListParams {
  status?: ProjectStatus;
  search?: string;
  limit?: number;
  offset?: number;
}

export interface ProjectCreatePayload {
  name: string;
  slug?: string;
  description?: string | null;
}

export interface ProjectUpdatePayload {
  name?: string;
  slug?: string;
  description?: string | null;
  status?: ProjectStatus;
}
