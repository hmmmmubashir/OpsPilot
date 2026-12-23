import { env } from "@/lib/env";
import { apiClient } from "@/services/apiClient";
import type {
  Investigation,
  InvestigationCreatePayload,
  InvestigationListParams,
  InvestigationListResponse,
  InvestigationReportResponse,
  InvestigationStepsResponse,
  RepositorySnapshotListResponse,
} from "@/types/investigation";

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

export function startInvestigation(
  orgId: string,
  projectId: string,
  payload: InvestigationCreatePayload,
): Promise<Investigation> {
  return apiClient.post<Investigation>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/investigations`,
    payload,
  );
}

export function listInvestigations(
  orgId: string,
  projectId: string,
  params: InvestigationListParams = {},
  signal?: AbortSignal,
): Promise<InvestigationListResponse> {
  const query = buildQuery({
    status: params.status,
    repository_id: params.repository_id,
    limit: params.limit,
    offset: params.offset,
  });
  return apiClient.get<InvestigationListResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/investigations${query}`,
    { signal },
  );
}

export function getInvestigation(
  orgId: string,
  projectId: string,
  investigationId: string,
  signal?: AbortSignal,
): Promise<Investigation> {
  return apiClient.get<Investigation>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/investigations/${investigationId}`,
    { signal },
  );
}

export function getInvestigationSteps(
  orgId: string,
  projectId: string,
  investigationId: string,
  signal?: AbortSignal,
): Promise<InvestigationStepsResponse> {
  return apiClient.get<InvestigationStepsResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/investigations/${investigationId}/steps`,
    { signal },
  );
}

export function getInvestigationReport(
  orgId: string,
  projectId: string,
  investigationId: string,
  signal?: AbortSignal,
): Promise<InvestigationReportResponse> {
  return apiClient.get<InvestigationReportResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/investigations/${investigationId}/report`,
    { signal },
  );
}

export function retryInvestigation(
  orgId: string,
  projectId: string,
  investigationId: string,
): Promise<Investigation> {
  return apiClient.post<Investigation>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/investigations/${investigationId}/retry`,
  );
}

export function listRepositorySnapshots(
  orgId: string,
  projectId: string,
  repoId: string,
  params: { limit?: number; offset?: number } = {},
  signal?: AbortSignal,
): Promise<RepositorySnapshotListResponse> {
  const query = buildQuery({
    limit: params.limit ?? 20,
    offset: params.offset ?? 0,
  });
  return apiClient.get<RepositorySnapshotListResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/repositories/${repoId}/code-structure/snapshots${query}`,
    { signal },
  );
}

export function buildInvestigationEventsUrl(
  orgId: string,
  projectId: string,
  investigationId: string,
  afterSequence = 0,
): string {
  const qs = afterSequence > 0 ? `?after_sequence=${afterSequence}` : "";
  return `${env.apiBaseUrl}/api/v1/organizations/${orgId}/projects/${projectId}/investigations/${investigationId}/events${qs}`;
}
