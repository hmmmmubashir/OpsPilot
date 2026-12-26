import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";

import * as approvalService from "@/services/approvalService";
import type {
  ActionExecution,
  ActionExecutionAuditEventListResponse,
  ActionExecutionCancelPayload,
  ActionExecutionRetryPayload,
  ActionProposalCancelPayload,
  ActionProposalCreatePayload,
  ActionProposalDecisionPayload,
  ActionProposalDetail,
  ActionProposalExecutePayload,
  ActionProposalListResponse,
  ActionProposalMarkStalePayload,
  ActionProposalSummary,
  ProposalAuditEventListResponse,
  ProposalListParams,
} from "@/types/approval";

export const approvalKeys = {
  orgAll: (orgId: string) => ["organizations", orgId, "proposals"] as const,
  orgList: (orgId: string, params: ProposalListParams) =>
    ["organizations", orgId, "proposals", "list", params] as const,
  projectList: (orgId: string, projectId: string, params: Omit<ProposalListParams, "project_id">) =>
    ["organizations", orgId, "projects", projectId, "proposals", "list", params] as const,
  detail: (orgId: string, projectId: string, proposalId: string) =>
    ["organizations", orgId, "projects", projectId, "proposals", proposalId] as const,
  audit: (orgId: string, projectId: string, proposalId: string) =>
    ["organizations", orgId, "projects", projectId, "proposals", proposalId, "audit"] as const,
  execution: (orgId: string, projectId: string, proposalId: string) =>
    [
      "organizations",
      orgId,
      "projects",
      projectId,
      "proposals",
      proposalId,
      "execution",
    ] as const,
  executionAudit: (orgId: string, projectId: string, proposalId: string) =>
    [
      "organizations",
      orgId,
      "projects",
      projectId,
      "proposals",
      proposalId,
      "execution",
      "audit",
    ] as const,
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

export function useProjectProposals(
  orgId: string | null,
  projectId: string | null | undefined,
  params: Omit<ProposalListParams, "project_id"> = {},
  enabled = true,
) {
  return useQuery<ActionProposalListResponse, Error>({
    queryKey: approvalKeys.projectList(orgId ?? "none", projectId ?? "none", params),
    queryFn: ({ signal }) =>
      approvalService.listProjectProposals(orgId!, projectId!, params, signal),
    enabled: Boolean(orgId && projectId && enabled),
    staleTime: 10_000,
  });
}

export function useProposalExecutionsForList(
  orgId: string | null,
  projectId: string | null | undefined,
  proposals: ActionProposalSummary[],
): Record<string, ActionExecution> {
  const executedProposals = proposals.filter(
    (item) => item.execution_status !== "NOT_EXECUTED",
  );
  const queries = useQueries({
    queries: executedProposals.map((item) => ({
      queryKey: approvalKeys.execution(orgId ?? "none", projectId ?? item.project_id, item.id),
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        approvalService.getProposalExecution(orgId!, projectId ?? item.project_id, item.id, signal),
      enabled: Boolean(orgId && (projectId ?? item.project_id)),
      staleTime: 10_000,
      retry: false,
    })),
  });

  const executionMap: Record<string, ActionExecution> = {};
  executedProposals.forEach((item, index) => {
    const data = queries[index]?.data;
    if (data) {
      executionMap[item.id] = data;
    }
  });
  return executionMap;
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
    refetchInterval: (query) => {
      const execStatus =
        query.state.data?.execution?.status ?? query.state.data?.execution_status;
      return execStatus === "QUEUED" || execStatus === "RUNNING" ? 2500 : false;
    },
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

function invalidateProposalQueries(
  queryClient: ReturnType<typeof useQueryClient>,
  orgId: string | null,
  updated: ActionProposalDetail,
) {
  if (!orgId) return;
  queryClient.setQueryData(
    approvalKeys.detail(orgId, updated.project_id, updated.id),
    updated,
  );
  void queryClient.invalidateQueries({ queryKey: approvalKeys.orgAll(orgId) });
  void queryClient.invalidateQueries({
    queryKey: approvalKeys.audit(orgId, updated.project_id, updated.id),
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
    onSuccess: (updated) => invalidateProposalQueries(queryClient, orgId, updated),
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
    onSuccess: (updated) => invalidateProposalQueries(queryClient, orgId, updated),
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
    onSuccess: (updated) => invalidateProposalQueries(queryClient, orgId, updated),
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
    onSuccess: (updated) => invalidateProposalQueries(queryClient, orgId, updated),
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
    onSuccess: (updated) => invalidateProposalQueries(queryClient, orgId, updated),
  });
}

export function useProposalExecution(
  orgId: string | null,
  projectId: string | null,
  proposalId: string | null,
  enabled = true,
) {
  return useQuery<ActionExecution, Error>({
    queryKey: approvalKeys.execution(orgId ?? "none", projectId ?? "none", proposalId ?? "none"),
    queryFn: ({ signal }) =>
      approvalService.getProposalExecution(orgId!, projectId!, proposalId!, signal),
    enabled: Boolean(orgId && projectId && proposalId && enabled),
    staleTime: 3_000,
    refetchInterval: (query) => {
      const st = query.state.data?.status;
      return st === "QUEUED" || st === "RUNNING" ? 2500 : false;
    },
  });
}

export function useExecutionAuditEvents(
  orgId: string | null,
  projectId: string | null,
  proposalId: string | null,
  enabled = true,
) {
  return useQuery<ActionExecutionAuditEventListResponse, Error>({
    queryKey: approvalKeys.executionAudit(
      orgId ?? "none",
      projectId ?? "none",
      proposalId ?? "none",
    ),
    queryFn: ({ signal }) =>
      approvalService.listExecutionAuditEvents(orgId!, projectId!, proposalId!, 100, 0, signal),
    enabled: Boolean(orgId && projectId && proposalId && enabled),
    staleTime: 5_000,
  });
}

function invalidateExecutionQueries(
  queryClient: ReturnType<typeof useQueryClient>,
  orgId: string | null,
  exec: ActionExecution,
) {
  if (!orgId) return;
  queryClient.setQueryData(
    approvalKeys.execution(orgId, exec.project_id, exec.proposal_id),
    exec,
  );
  void queryClient.invalidateQueries({
    queryKey: approvalKeys.executionAudit(orgId, exec.project_id, exec.proposal_id),
  });
  void queryClient.invalidateQueries({
    queryKey: approvalKeys.detail(orgId, exec.project_id, exec.proposal_id),
  });
  void queryClient.invalidateQueries({ queryKey: approvalKeys.orgAll(orgId) });
}

export function useExecuteProposal(orgId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<
    ActionExecution,
    Error,
    {
      projectId: string;
      proposalId: string;
      payload: ActionProposalExecutePayload;
      idempotencyKey?: string;
    }
  >({
    mutationFn: ({ projectId, proposalId, payload, idempotencyKey }) => {
      if (!orgId) throw new Error("No active organization selected.");
      return approvalService.executeProposal(orgId, projectId, proposalId, payload, idempotencyKey);
    },
    onSuccess: (exec) => invalidateExecutionQueries(queryClient, orgId, exec),
  });
}

export function useCancelExecution(orgId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<
    ActionExecution,
    Error,
    { projectId: string; proposalId: string; payload?: ActionExecutionCancelPayload }
  >({
    mutationFn: ({ projectId, proposalId, payload }) => {
      if (!orgId) throw new Error("No active organization selected.");
      return approvalService.cancelProposalExecution(orgId, projectId, proposalId, payload);
    },
    onSuccess: (exec) => invalidateExecutionQueries(queryClient, orgId, exec),
  });
}

export function useRetryExecution(orgId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<
    ActionExecution,
    Error,
    { projectId: string; proposalId: string; payload?: ActionExecutionRetryPayload }
  >({
    mutationFn: ({ projectId, proposalId, payload }) => {
      if (!orgId) throw new Error("No active organization selected.");
      return approvalService.retryProposalExecution(orgId, projectId, proposalId, payload);
    },
    onSuccess: (exec) => invalidateExecutionQueries(queryClient, orgId, exec),
  });
}
