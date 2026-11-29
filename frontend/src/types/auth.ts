export interface OrganizationMembershipSummary {
  organization_id: string;
  organization_name: string;
  organization_slug: string;
  role: string;
}

export interface AuthenticatedUser {
  id: string;
  email: string;
  full_name: string;
  is_active: boolean;
  created_at: string;
  organizations: OrganizationMembershipSummary[];
}

export interface LoginPayload {
  email: string;
  password: string;
}

export interface RegisterPayload {
  email: string;
  password: string;
  full_name: string;
  organization_name?: string;
}

export interface CsrfTokenResponse {
  csrf_token: string;
}

export interface AuthStatusResponse {
  message: string;
}
