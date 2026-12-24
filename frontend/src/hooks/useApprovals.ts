import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import * as approvalService from "@/services/approvalService";
import type {
  ActionProposalCancelPayload,
  ActionProposalCreatePayload,
  ActionProposalDecisionPayload,
  ActionProposalDetail,
  ActionProposalListResponse,
  ActionProposalMarkStalePayload,
  ProposalAuditEventListResponse,
  ProposalListParams,
} from "@/types/approval";

export const approvalKeys = {
  orgAll: (orgId: string) => ["organizations", orgId, "proposals"] as const,
  orgList: (orgId: string, params: ProposalListParams) =>
    ["organizations", orgId, "proposals", "list", params] as const,
  detail: (orgId: string, projectId: string, proposalId: string) =>
    ["organizations", orgId, "projects", projectId, "proposals", proposalId] as const,
  audit: (orgId: string, projectId: string, proposalId: string) =>
    ["organizations", orgId, "projects", projectId, "proposals", proposalId, "audit"] as const,
};

export function useOrganizationProposals(
  orgId: string | null,
  params: ProposalListParams = {},
) {
  return useQuery<ActionProposalListResponse, Error>({
    queryKey: approvalKeys.orgList(orgId ?? "none", params),
    queryFn: ({ signal }) => approvalService.listOrganizationProposals(orgId!, params, signal),
    enabled: Boolean(orgId),
    staleTime: 10_000,
  });
}

export function useProposalDetail(
  orgId: string | null,
  projectId: string | null,
  proposalId: string | null,
) {
  return useQuery<ActionProposalDetail, Error>({
    queryKey: approvalKeys.detail(orgId ?? "none", projectId ?? "none", proposalId ?? "none"),
    queryFn: ({ signal }) =>
      approvalService.getProposalDetail(orgId!, projectId!, proposalId!, signal),
    enabled: Boolean(orgId && projectId && proposalId),
    staleTime: 5_000,
  });
}

export function useProposalAuditEvents(
  orgId: string | null,
  projectId: string | null,
  proposalId: string | null,
) {
  return useQuery<ProposalAuditEventListResponse, Error>({
    queryKey: approvalKeys.audit(orgId ?? "none", projectId ?? "none", proposalId ?? "none"),
    queryFn: ({ signal }) =>
      approvalService.listProposalAuditEvents(orgId!, projectId!, proposalId!, 100, 0, signal),
    enabled: Boolean(orgId && projectId && proposalId),
    staleTime: 5_000,
  });
}

export function useCreateAndMaybeSubmitProposal(orgId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<
    ActionProposalDetail,
    Error,
    { projectId: string; payload: ActionProposalCreatePayload; autoSubmit: boolean }
  >({
    mutationFn: async ({ projectId, payload, autoSubmit }) => {
      if (!orgId) {
        throw new Error("No active organization selected.");
      }
      const draft = await approvalService.createDraftProposal(orgId, projectId, payload);
      if (!autoSubmit) {
        return draft;
      }
      return approvalService.submitProposal(orgId, projectId, draft.id);
    },
    onSuccess: () => {
      if (orgId) {
        void queryClient.invalidateQueries({ queryKey: approvalKeys.orgAll(orgId) });
      }
    },
  });
}

export function useSubmitProposal(orgId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<
    ActionProposalDetail,
    Error,
    { projectId: string; proposalId: string; ttlHours?: number }
  >({
    mutationFn: ({ projectId, proposalId, ttlHours }) => {
      if (!orgId) throw new Error("No active organization selected.");
      return approvalService.submitProposal(orgId, projectId, proposalId, ttlHours);
    },
    onSuccess: (updated) => {
      if (orgId) {
        queryClient.setQueryData(
          approvalKeys.detail(orgId, updated.project_id, updated.id),
          updated,
        );
        void queryClient.invalidateQueries({ queryKey: approvalKeys.orgAll(orgId) });
        void queryClient.invalidateQueries({
          queryKey: approvalKeys.audit(orgId, updated.project_id, updated.id),
        });
      }
    },
  });
}

export function useApproveProposal(orgId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<
    ActionProposalDetail,
    Error,
    {
      projectId: string;
      proposalId: string;
      payload: ActionProposalDecisionPayload;
      idempotencyKey?: string;
    }
  >({
    mutationFn: ({ projectId, proposalId, payload, idempotencyKey }) => {
      if (!orgId) throw new Error("No active organization selected.");
      return approvalService.approveProposal(
        orgId,
        projectId,
        proposalId,
        payload,
        idempotencyKey,
      );
    },
    onSuccess: (updated) => {
      if (orgId) {
        queryClient.setQueryData(
          approvalKeys.detail(orgId, updated.project_id, updated.id),
          updated,
        );
        void queryClient.invalidateQueries({ queryKey: approvalKeys.orgAll(orgId) });
        void queryClient.invalidateQueries({
          queryKey: approvalKeys.audit(orgId, updated.project_id, updated.id),
        });
      }
    },
  });
}

export function useRejectProposal(orgId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<
    ActionProposalDetail,
    Error,
    {
      projectId: string;
      proposalId: string;
      payload: ActionProposalDecisionPayload;
      idempotencyKey?: string;
    }
  >({
    mutationFn: ({ projectId, proposalId, payload, idempotencyKey }) => {
      if (!orgId) throw new Error("No active organization selected.");
      return approvalService.rejectProposal(
        orgId,
        projectId,
        proposalId,
        payload,
        idempotencyKey,
      );
    },
    onSuccess: (updated) => {
      if (orgId) {
        queryClient.setQueryData(
          approvalKeys.detail(orgId, updated.project_id, updated.id),
          updated,
        );
        void queryClient.invalidateQueries({ queryKey: approvalKeys.orgAll(orgId) });
        void queryClient.invalidateQueries({
          queryKey: approvalKeys.audit(orgId, updated.project_id, updated.id),
        });
      }
    },
  });
}

export function useCancelProposal(orgId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<
    ActionProposalDetail,
    Error,
    { projectId: string; proposalId: string; payload?: ActionProposalCancelPayload }
  >({
    mutationFn: ({ projectId, proposalId, payload }) => {
      if (!orgId) throw new Error("No active organization selected.");
      return approvalService.cancelProposal(orgId, projectId, proposalId, payload);
    },
    onSuccess: (updated) => {
      if (orgId) {
        queryClient.setQueryData(
          approvalKeys.detail(orgId, updated.project_id, updated.id),
          updated,
        );
        void queryClient.invalidateQueries({ queryKey: approvalKeys.orgAll(orgId) });
        void queryClient.invalidateQueries({
          queryKey: approvalKeys.audit(orgId, updated.project_id, updated.id),
        });
      }
    },
  });
}

export function useMarkProposalStale(orgId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<
    ActionProposalDetail,
    Error,
    { projectId: string; proposalId: string; payload: ActionProposalMarkStalePayload }
  >({
    mutationFn: ({ projectId, proposalId, payload }) => {
      if (!orgId) throw new Error("No active organization selected.");
      return approvalService.markProposalStale(orgId, projectId, proposalId, payload);
    },
    onSuccess: (updated) => {
      if (orgId) {
        queryClient.setQueryData(
          approvalKeys.detail(orgId, updated.project_id, updated.id),
          updated,
        );
        void queryClient.invalidateQueries({ queryKey: approvalKeys.orgAll(orgId) });
        void queryClient.invalidateQueries({
          queryKey: approvalKeys.audit(orgId, updated.project_id, updated.id),
        });
      }
    },
  });
}
