import { apiClient } from "@/services/apiClient";
import type {
  DocumentDetail,
  DocumentListResponse,
  DocumentUploadPayload,
  DocumentUploadResponse,
  ProjectDocumentListParams,
} from "@/types/document";

function buildQuery(entries: Record<string, string | number | boolean | undefined>): string {
  const searchParams = new URLSearchParams();
  for (const [key, value] of Object.entries(entries)) {
    if (value !== undefined && value !== "") {
      searchParams.set(key, String(value));
    }
  }
  const qs = searchParams.toString();
  return qs ? `?${qs}` : "";
}

export function listProjectDocuments(
  orgId: string,
  projectId: string,
  params: ProjectDocumentListParams = {},
  signal?: AbortSignal,
): Promise<DocumentListResponse> {
  const query = buildQuery({
    source_type: params.source_type,
    status: params.status,
    mime_type: params.mime_type,
    search: params.search,
    limit: params.limit,
    offset: params.offset,
  });
  return apiClient.get<DocumentListResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/documents${query}`,
    { signal },
  );
}

export function getProjectDocument(
  orgId: string,
  projectId: string,
  documentId: string,
  options: { includePreview?: boolean } = {},
  signal?: AbortSignal,
): Promise<DocumentDetail> {
  const query = buildQuery({
    include_preview: options.includePreview ? true : undefined,
  });
  return apiClient.get<DocumentDetail>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/documents/${documentId}${query}`,
    { signal },
  );
}

export function uploadProjectDocument(
  orgId: string,
  projectId: string,
  payload: DocumentUploadPayload,
): Promise<DocumentUploadResponse> {
  const formData = new FormData();
  formData.append("file", payload.file);
  const trimmedTitle = payload.title?.trim();
  if (trimmedTitle) {
    formData.append("title", trimmedTitle);
  }
  // Never manually specify multipart Content-Type; browser generates boundary automatically.
  return apiClient.post<DocumentUploadResponse>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/documents`,
    formData,
  );
}

export function deleteProjectDocument(
  orgId: string,
  projectId: string,
  documentId: string,
): Promise<void> {
  return apiClient.delete<void>(
    `/api/v1/organizations/${orgId}/projects/${projectId}/documents/${documentId}`,
  );
}
