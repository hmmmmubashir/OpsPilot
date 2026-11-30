export type MembershipRole = "owner" | "admin" | "member" | "viewer";

export interface OrganizationSummary {
  id: string;
  name: string;
  slug: string;
  role: MembershipRole;
  project_count: number;
  created_at: string;
  updated_at: string;
}

export interface OrganizationDetail extends OrganizationSummary {
  member_count: number;
}

export interface OrganizationCreatePayload {
  name: string;
  slug?: string;
}

export interface OrganizationUpdatePayload {
  name?: string;
  slug?: string;
}

export interface OrganizationDeletePayload {
  confirm_slug: string;
}

export interface OrganizationMember {
  id: string;
  user_id: string;
  email: string;
  full_name: string;
  is_active: boolean;
  role: MembershipRole;
  created_at: string;
}

export interface MemberAddPayload {
  email: string;
  role: MembershipRole;
}

export interface MemberRoleUpdatePayload {
  role: MembershipRole;
}

export interface OwnershipTransferPayload {
  target_user_id: string;
  demote_current_owner_to: "admin" | "member";
}
