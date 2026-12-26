import { apiClient } from "@/services/apiClient";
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
  ProposalAuditEventListResponse,
  ProposalListParams,
} from "@/types/approval";

function buildQuery(entries: Record<string, string | number | undefined>): string {
  const searchParams = new URLSearchParams();
  for (const [key, value] of Object.entries(entries)) {
    if (value !== undefined && value !== "") {
      searchParams.set(key, String(value));
    }
  }
  const qs = searchParams.toString();
  return qs ? `?${qs}` : "";
}

export function listOrganizationProposals(
  orgId: string,
  params: ProposalListParams = {},
  signal?: AbortSignal,
): Promise<ActionProposalListResponse> {
  const query = buildQuery({
    project_id: params.project_id,
    repository_id: params.repository_id,
    source_investigation_id: params.source_investigation_id,
    status: params.status,
    action_type: params.action_type,
    limit: params.limit,
    offset: params.offset,
  });
  return apiClient.get<ActionProposalListResponse>(
    `/api/v1/organizations/${orgId}/proposals${query}`,
    { signal },
  );
}

export function listProjectProposals(
  orgId: string,
  projectId: string,
  params: Omit<ProposalListParams, "project_id"> = {},
  signal?: AbortSignal,
): Promise<ActionProposalListResponse> {
  const query = buildQuery({
    repository_id: params.repository_id,
    source_investigation_id: params.source_investigation_id,
    status: params.status,
    action_type: params.action_type,
    limit: params.limit,
    offset: params.offset,
  });
  return apiClient.get<ActionProposalListResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals${query}`,
    { signal },
  );
}

export function getProposalDetail(
  orgId: string,
  projectId: string,
  proposalId: string,
  signal?: AbortSignal,
): Promise<ActionProposalDetail> {
  return apiClient.get<ActionProposalDetail>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}`,
    { signal },
  );
}

export function createDraftProposal(
  orgId: string,
  projectId: string,
  payload: ActionProposalCreatePayload,
): Promise<ActionProposalDetail> {
  return apiClient.post<ActionProposalDetail>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals`,
    payload,
  );
}

export function submitProposal(
  orgId: string,
  projectId: string,
  proposalId: string,
  ttlHours?: number,
  idempotencyKey?: string,
): Promise<ActionProposalDetail> {
  return apiClient.post<ActionProposalDetail>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}/submit`,
    ttlHours !== undefined ? { ttl_hours: ttlHours } : {},
    idempotencyKey ? { headers: { "Idempotency-Key": idempotencyKey } } : undefined,
  );
}

export function approveProposal(
  orgId: string,
  projectId: string,
  proposalId: string,
  payload: ActionProposalDecisionPayload,
  idempotencyKey?: string,
): Promise<ActionProposalDetail> {
  return apiClient.post<ActionProposalDetail>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}/approve`,
    payload,
    idempotencyKey ? { headers: { "Idempotency-Key": idempotencyKey } } : undefined,
  );
}

export function rejectProposal(
  orgId: string,
  projectId: string,
  proposalId: string,
  payload: ActionProposalDecisionPayload,
  idempotencyKey?: string,
): Promise<ActionProposalDetail> {
  return apiClient.post<ActionProposalDetail>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}/reject`,
    payload,
    idempotencyKey ? { headers: { "Idempotency-Key": idempotencyKey } } : undefined,
  );
}

export function cancelProposal(
  orgId: string,
  projectId: string,
  proposalId: string,
  payload: ActionProposalCancelPayload = {},
  idempotencyKey?: string,
): Promise<ActionProposalDetail> {
  return apiClient.post<ActionProposalDetail>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}/cancel`,
    payload,
    idempotencyKey ? { headers: { "Idempotency-Key": idempotencyKey } } : undefined,
  );
}

export function markProposalStale(
  orgId: string,
  projectId: string,
  proposalId: string,
  payload: ActionProposalMarkStalePayload,
): Promise<ActionProposalDetail> {
  return apiClient.post<ActionProposalDetail>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}/mark-stale`,
    payload,
  );
}

export function listProposalAuditEvents(
  orgId: string,
  projectId: string,
  proposalId: string,
  limit = 50,
  offset = 0,
  signal?: AbortSignal,
): Promise<ProposalAuditEventListResponse> {
  const query = buildQuery({ limit, offset });
  return apiClient.get<ProposalAuditEventListResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}/audit-events${query}`,
    { signal },
  );
}

export function executeProposal(
  orgId: string,
  projectId: string,
  proposalId: string,
  payload: ActionProposalExecutePayload,
  idempotencyKey?: string,
): Promise<ActionExecution> {
  return apiClient.post<ActionExecution>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}/execute`,
    payload,
    idempotencyKey ? { headers: { "Idempotency-Key": idempotencyKey } } : undefined,
  );
}

export function getProposalExecution(
  orgId: string,
  projectId: string,
  proposalId: string,
  signal?: AbortSignal,
): Promise<ActionExecution> {
  return apiClient.get<ActionExecution>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}/execution`,
    { signal },
  );
}

export function listExecutionAuditEvents(
  orgId: string,
  projectId: string,
  proposalId: string,
  limit = 100,
  offset = 0,
  signal?: AbortSignal,
): Promise<ActionExecutionAuditEventListResponse> {
  const query = buildQuery({ limit, offset });
  return apiClient.get<ActionExecutionAuditEventListResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}/execution/audit-events${query}`,
    { signal },
  );
}

export function cancelProposalExecution(
  orgId: string,
  projectId: string,
  proposalId: string,
  payload: ActionExecutionCancelPayload = {},
): Promise<ActionExecution> {
  return apiClient.post<ActionExecution>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}/execution/cancel`,
    payload,
  );
}

export function retryProposalExecution(
  orgId: string,
  projectId: string,
  proposalId: string,
  payload: ActionExecutionRetryPayload = {},
): Promise<ActionExecution> {
  return apiClient.post<ActionExecution>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/proposals/${proposalId}/execution/retry`,
    payload,
  );
}
