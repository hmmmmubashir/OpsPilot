import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { AUTH_QUERY_KEY } from "@/hooks/useAuth";
import * as organizationService from "@/services/organizationService";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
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

export const organizationKeys = {
  all: ["organizations"] as const,
  detail: (orgId: string) => ["organizations", orgId] as const,
  members: (orgId: string) => ["organizations", orgId, "members"] as const,
};

export function useOrganizations() {
  return useQuery<OrganizationSummary[], Error>({
    queryKey: organizationKeys.all,
    queryFn: ({ signal }) => organizationService.listOrganizations(signal),
    staleTime: 30_000,
  });
}

/**
 * Resolves the active organization against the server-verified organizations list.
 * Automatically falls back if a previously stored ID was deleted or membership was revoked.
 */
export function useActiveOrganization() {
  const query = useOrganizations();
  const activeOrganizationId = useWorkspaceStore((s) => s.activeOrganizationId);
  const setActiveOrganizationId = useWorkspaceStore((s) => s.setActiveOrganizationId);

  const organizations = query.data ?? [];
  const activeOrganization =
    organizations.find((org) => org.id === activeOrganizationId) ?? organizations[0] ?? null;

  useEffect(() => {
    if (!query.isSuccess) return;
    if (activeOrganization && activeOrganization.id !== activeOrganizationId) {
      setActiveOrganizationId(activeOrganization.id);
    } else if (!activeOrganization && activeOrganizationId !== null) {
      setActiveOrganizationId(null);
    }
  }, [query.isSuccess, activeOrganization, activeOrganizationId, setActiveOrganizationId]);

  return {
    ...query,
    organizations,
    activeOrganization,
    setActiveOrganizationId,
  };
}

export function useOrganizationDetail(orgId: string | null) {
  return useQuery<OrganizationDetail, Error>({
    queryKey: organizationKeys.detail(orgId ?? "none"),
    queryFn: ({ signal }) => organizationService.getOrganization(orgId!, signal),
    enabled: Boolean(orgId),
    staleTime: 30_000,
  });
}

export function useOrganizationMembers(orgId: string | null) {
  return useQuery<OrganizationMember[], Error>({
    queryKey: organizationKeys.members(orgId ?? "none"),
    queryFn: ({ signal }) => organizationService.listMembers(orgId!, signal),
    enabled: Boolean(orgId),
    staleTime: 15_000,
  });
}

export function useCreateOrganization() {
  const queryClient = useQueryClient();
  const setActiveOrganizationId = useWorkspaceStore((s) => s.setActiveOrganizationId);

  return useMutation<OrganizationDetail, Error, OrganizationCreatePayload>({
    mutationFn: organizationService.createOrganization,
    onSuccess: (created) => {
      queryClient.setQueryData<OrganizationSummary[]>(organizationKeys.all, (old) => {
        if (!old) return [created];
        return old.some((org) => org.id === created.id) ? old : [...old, created];
      });
      setActiveOrganizationId(created.id);
      queryClient.invalidateQueries({ queryKey: organizationKeys.all });
      queryClient.invalidateQueries({ queryKey: AUTH_QUERY_KEY });
    },
  });
}

export function useUpdateOrganization(orgId: string) {
  const queryClient = useQueryClient();

  return useMutation<OrganizationDetail, Error, OrganizationUpdatePayload>({
    mutationFn: (payload) => organizationService.updateOrganization(orgId, payload),
    onSuccess: (updated) => {
      queryClient.setQueryData(organizationKeys.detail(orgId), updated);
      queryClient.invalidateQueries({ queryKey: organizationKeys.all });
      queryClient.invalidateQueries({ queryKey: AUTH_QUERY_KEY });
    },
  });
}

export function useDeleteOrganization() {
  const queryClient = useQueryClient();
  const clearActiveOrganization = useWorkspaceStore((s) => s.clearActiveOrganization);

  return useMutation<void, Error, { orgId: string; payload: OrganizationDeletePayload }>({
    mutationFn: ({ orgId, payload }) => organizationService.deleteOrganization(orgId, payload),
    onSuccess: (_, { orgId }) => {
      clearActiveOrganization();
      queryClient.removeQueries({ queryKey: organizationKeys.detail(orgId) });
      queryClient.invalidateQueries({ queryKey: organizationKeys.all });
      queryClient.invalidateQueries({ queryKey: AUTH_QUERY_KEY });
    },
  });
}

export function useAddMember(orgId: string) {
  const queryClient = useQueryClient();

  return useMutation<OrganizationMember, Error, MemberAddPayload>({
    mutationFn: (payload) => organizationService.addMember(orgId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: organizationKeys.members(orgId) });
      queryClient.invalidateQueries({ queryKey: organizationKeys.detail(orgId) });
    },
  });
}

export function useUpdateMemberRole(orgId: string) {
  const queryClient = useQueryClient();

  return useMutation<
    OrganizationMember,
    Error,
    { userId: string; payload: MemberRoleUpdatePayload }
  >({
    mutationFn: ({ userId, payload }) =>
      organizationService.updateMemberRole(orgId, userId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: organizationKeys.members(orgId) });
      queryClient.invalidateQueries({ queryKey: organizationKeys.all });
      queryClient.invalidateQueries({ queryKey: AUTH_QUERY_KEY });
    },
  });
}

export function useRemoveMember(orgId: string) {
  const queryClient = useQueryClient();

  return useMutation<void, Error, { userId: string; isSelf: boolean }>({
    mutationFn: ({ userId }) => organizationService.removeMember(orgId, userId),
    onSuccess: (_, { isSelf }) => {
      if (isSelf) {
        queryClient.removeQueries({ queryKey: organizationKeys.detail(orgId) });
      } else {
        queryClient.invalidateQueries({ queryKey: organizationKeys.members(orgId) });
        queryClient.invalidateQueries({ queryKey: organizationKeys.detail(orgId) });
      }
      queryClient.invalidateQueries({ queryKey: organizationKeys.all });
      queryClient.invalidateQueries({ queryKey: AUTH_QUERY_KEY });
    },
  });
}

export function useTransferOwnership(orgId: string) {
  const queryClient = useQueryClient();

  return useMutation<OrganizationMember[], Error, OwnershipTransferPayload>({
    mutationFn: (payload) => organizationService.transferOwnership(orgId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: organizationKeys.members(orgId) });
      queryClient.invalidateQueries({ queryKey: organizationKeys.detail(orgId) });
      queryClient.invalidateQueries({ queryKey: organizationKeys.all });
      queryClient.invalidateQueries({ queryKey: AUTH_QUERY_KEY });
    },
  });
}
