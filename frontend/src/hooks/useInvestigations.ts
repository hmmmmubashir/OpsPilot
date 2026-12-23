import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import * as investigationService from "@/services/investigationService";
import {
  isActiveInvestigationStatus,
  type Investigation,
  type InvestigationCreatePayload,
  type InvestigationListParams,
  type InvestigationListResponse,
  type InvestigationReportResponse,
  type InvestigationStepsResponse,
  type RepositorySnapshotListResponse,
} from "@/types/investigation";

export const INVESTIGATION_POLL_INTERVAL_MS = 2500;

export const investigationKeys = {
  projectAll: (orgId: string, projectId: string) =>
    ["organizations", orgId, "projects", projectId, "investigations"] as const,
  projectList: (orgId: string, projectId: string, params: InvestigationListParams) =>
    ["organizations", orgId, "projects", projectId, "investigations", "list", params] as const,
  detail: (orgId: string, projectId: string, investigationId: string) =>
    ["organizations", orgId, "projects", projectId, "investigations", investigationId] as const,
  steps: (orgId: string, projectId: string, investigationId: string) =>
    [
      "organizations",
      orgId,
      "projects",
      projectId,
      "investigations",
      investigationId,
      "steps",
    ] as const,
  report: (orgId: string, projectId: string, investigationId: string) =>
    [
      "organizations",
      orgId,
      "projects",
      projectId,
      "investigations",
      investigationId,
      "report",
    ] as const,
  snapshots: (orgId: string, projectId: string, repoId: string) =>
    [
      "organizations",
      orgId,
      "projects",
      projectId,
      "repositories",
      repoId,
      "snapshots",
    ] as const,
};

export function useProjectInvestigations(
  orgId: string | null,
  projectId: string | undefined,
  params: InvestigationListParams = {},
) {
  return useQuery<InvestigationListResponse, Error>({
    queryKey: investigationKeys.projectList(orgId ?? "none", projectId ?? "none", params),
    queryFn: ({ signal }) =>
      investigationService.listInvestigations(orgId!, projectId!, params, signal),
    enabled: Boolean(orgId && projectId),
    staleTime: 5_000,
    refetchIntervalInBackground: false,
    refetchInterval: (query) => {
      const items = query.state.data?.items;
      if (!items) return false;
      return items.some((item) => isActiveInvestigationStatus(item.status))
        ? INVESTIGATION_POLL_INTERVAL_MS
        : false;
    },
  });
}

export function useInvestigationDetail(
  orgId: string | null,
  projectId: string | undefined,
  investigationId: string | undefined,
  pollFallback = false,
) {
  return useQuery<Investigation, Error>({
    queryKey: investigationKeys.detail(
      orgId ?? "none",
      projectId ?? "none",
      investigationId ?? "none",
    ),
    queryFn: ({ signal }) =>
      investigationService.getInvestigation(orgId!, projectId!, investigationId!, signal),
    enabled: Boolean(orgId && projectId && investigationId),
    retry: false,
    staleTime: 2_000,
    refetchIntervalInBackground: false,
    refetchInterval: (query) => {
      if (!pollFallback) return false;
      const status = query.state.data?.status;
      return isActiveInvestigationStatus(status) ? INVESTIGATION_POLL_INTERVAL_MS : false;
    },
  });
}

export function useInvestigationSteps(
  orgId: string | null,
  projectId: string | undefined,
  investigationId: string | undefined,
  pollFallback = false,
) {
  return useQuery<InvestigationStepsResponse, Error>({
    queryKey: investigationKeys.steps(
      orgId ?? "none",
      projectId ?? "none",
      investigationId ?? "none",
    ),
    queryFn: ({ signal }) =>
      investigationService.getInvestigationSteps(orgId!, projectId!, investigationId!, signal),
    enabled: Boolean(orgId && projectId && investigationId),
    retry: false,
    staleTime: 2_000,
    refetchIntervalInBackground: false,
    refetchInterval: (query) => {
      if (!pollFallback) return false;
      const status = query.state.data?.status;
      return isActiveInvestigationStatus(status) ? INVESTIGATION_POLL_INTERVAL_MS : false;
    },
  });
}

export function useInvestigationReport(
  orgId: string | null,
  projectId: string | undefined,
  investigationId: string | undefined,
  enabled: boolean,
) {
  return useQuery<InvestigationReportResponse, Error>({
    queryKey: investigationKeys.report(
      orgId ?? "none",
      projectId ?? "none",
      investigationId ?? "none",
    ),
    queryFn: ({ signal }) =>
      investigationService.getInvestigationReport(orgId!, projectId!, investigationId!, signal),
    enabled: Boolean(orgId && projectId && investigationId && enabled),
    retry: false,
    staleTime: 30_000,
  });
}

export function useRepositorySnapshots(
  orgId: string | null,
  projectId: string | undefined,
  repoId: string | null | undefined,
) {
  return useQuery<RepositorySnapshotListResponse, Error>({
    queryKey: investigationKeys.snapshots(orgId ?? "none", projectId ?? "none", repoId ?? "none"),
    queryFn: ({ signal }) =>
      investigationService.listRepositorySnapshots(orgId!, projectId!, repoId!, { limit: 30 }, signal),
    enabled: Boolean(orgId && projectId && repoId),
    staleTime: 15_000,
  });
}

export function useStartInvestigation(orgId: string, projectId: string) {
  const queryClient = useQueryClient();

  return useMutation<Investigation, Error, InvestigationCreatePayload>({
    mutationFn: (payload) => investigationService.startInvestigation(orgId, projectId, payload),
    onSuccess: (created) => {
      queryClient.setQueryData(investigationKeys.detail(orgId, projectId, created.id), created);
      queryClient.invalidateQueries({ queryKey: investigationKeys.projectAll(orgId, projectId) });
    },
  });
}

export function useRetryInvestigation(orgId: string, projectId: string, investigationId: string) {
  const queryClient = useQueryClient();

  return useMutation<Investigation, Error, void>({
    mutationFn: () => investigationService.retryInvestigation(orgId, projectId, investigationId),
    onSuccess: (retried) => {
      queryClient.setQueryData(
        investigationKeys.detail(orgId, projectId, investigationId),
        retried,
      );
      queryClient.removeQueries({
        queryKey: investigationKeys.report(orgId, projectId, investigationId),
      });
      queryClient.invalidateQueries({
        queryKey: investigationKeys.steps(orgId, projectId, investigationId),
      });
      queryClient.invalidateQueries({ queryKey: investigationKeys.projectAll(orgId, projectId) });
    },
  });
}
