import { apiClient } from "@/services/apiClient";
import type {
  MemberAddPayload,
  MemberRoleUpdatePayload,
  OrganizationCreatePayload,
  OrganizationDeletePayload,
  OrganizationDetail,
  OrganizationMember,
  OrganizationSummary,
  OrganizationUpdatePayload,
  OwnershipTransferPayload,
} from "@/types/organization";

export function listOrganizations(signal?: AbortSignal): Promise<OrganizationSummary[]> {
  return apiClient.get<OrganizationSummary[]>("/api/v1/organizations", { signal });
}

export function createOrganization(payload: OrganizationCreatePayload): Promise<OrganizationDetail> {
  return apiClient.post<OrganizationDetail>("/api/v1/organizations", payload);
}

export function getOrganization(orgId: string, signal?: AbortSignal): Promise<OrganizationDetail> {
  return apiClient.get<OrganizationDetail>(`/api/v1/organizations/${orgId}`, { signal });
}

export function updateOrganization(
  orgId: string,
  payload: OrganizationUpdatePayload,
): Promise<OrganizationDetail> {
  return apiClient.patch<OrganizationDetail>(`/api/v1/organizations/${orgId}`, payload);
}

export function deleteOrganization(
  orgId: string,
  payload: OrganizationDeletePayload,
): Promise<void> {
  return apiClient.delete<void>(`/api/v1/organizations/${orgId}`, payload);
}

export function listMembers(orgId: string, signal?: AbortSignal): Promise<OrganizationMember[]> {
  return apiClient.get<OrganizationMember[]>(`/api/v1/organizations/${orgId}/members`, { signal });
}

export function addMember(orgId: string, payload: MemberAddPayload): Promise<OrganizationMember> {
  return apiClient.post<OrganizationMember>(`/api/v1/organizations/${orgId}/members`, payload);
}

export function updateMemberRole(
  orgId: string,
  userId: string,
  payload: MemberRoleUpdatePayload,
): Promise<OrganizationMember> {
  return apiClient.patch<OrganizationMember>(
    `/api/v1/organizations/${orgId}/members/${userId}`,
    payload,
  );
}

export function removeMember(orgId: string, userId: string): Promise<void> {
  return apiClient.delete<void>(`/api/v1/organizations/${orgId}/members/${userId}`);
}

export function transferOwnership(
  orgId: string,
  payload: OwnershipTransferPayload,
): Promise<OrganizationMember[]> {
  return apiClient.post<OrganizationMember[]>(
    `/api/v1/organizations/${orgId}/transfer-ownership`,
    payload,
  );
}
