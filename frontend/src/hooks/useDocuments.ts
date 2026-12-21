import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { documentKeys, ingestionJobKeys } from "@/hooks/ingestionKeys";
import * as documentService from "@/services/documentService";
import type {
  DocumentDetail,
  DocumentListResponse,
  DocumentUploadPayload,
  DocumentUploadResponse,
  ProjectDocumentListParams,
} from "@/types/document";

export { documentKeys };

const DOC_POLL_INTERVAL_MS = 2500;

export function useProjectDocuments(
  orgId: string | null,
  projectId: string | undefined,
  params: ProjectDocumentListParams = {},
) {
  return useQuery<DocumentListResponse, Error>({
    queryKey: documentKeys.projectList(orgId ?? "none", projectId ?? "none", params),
    queryFn: ({ signal }) =>
      documentService.listProjectDocuments(orgId!, projectId!, params, signal),
    enabled: Boolean(orgId && projectId),
    staleTime: 10_000,
    refetchIntervalInBackground: false,
    refetchInterval: (query) => {
      const items = query.state.data?.items;
      if (!items) return false;
      return items.some((doc) => doc.status === "pending" || doc.status === "processing")
        ? DOC_POLL_INTERVAL_MS
        : false;
    },
  });
}

export function useProjectDocumentDetail(
  orgId: string | null,
  projectId: string | undefined,
  documentId: string | null,
  options: { includePreview?: boolean; enabled?: boolean } = {},
) {
  const includePreview = Boolean(options.includePreview);
  const enabled = options.enabled ?? true;
  return useQuery<DocumentDetail, Error>({
    queryKey: documentKeys.detail(
      orgId ?? "none",
      projectId ?? "none",
      documentId ?? "none",
      includePreview,
    ),
    queryFn: ({ signal }) =>
      documentService.getProjectDocument(
        orgId!,
        projectId!,
        documentId!,
        { includePreview },
        signal,
      ),
    enabled: Boolean(orgId && projectId && documentId && enabled),
    staleTime: 10_000,
    refetchIntervalInBackground: false,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === "pending" || status === "processing" ? DOC_POLL_INTERVAL_MS : false;
    },
  });
}

export function useUploadDocument(orgId: string, projectId: string) {
  const queryClient = useQueryClient();

  return useMutation<DocumentUploadResponse, Error, DocumentUploadPayload>({
    mutationFn: (payload) => documentService.uploadProjectDocument(orgId, projectId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: documentKeys.projectAll(orgId, projectId),
      });
      queryClient.invalidateQueries({
        queryKey: ingestionJobKeys.projectAll(orgId, projectId),
      });
    },
  });
}

export function useDeleteDocument(orgId: string, projectId: string) {
  const queryClient = useQueryClient();

  return useMutation<void, Error, string>({
    mutationFn: (documentId) => documentService.deleteProjectDocument(orgId, projectId, documentId),
    onSuccess: (_, documentId) => {
      queryClient.invalidateQueries({
        queryKey: documentKeys.projectAll(orgId, projectId),
      });
      queryClient.removeQueries({
        queryKey: documentKeys.detail(orgId, projectId, documentId, true),
      });
      queryClient.removeQueries({
        queryKey: documentKeys.detail(orgId, projectId, documentId, false),
      });
      queryClient.invalidateQueries({
        queryKey: ingestionJobKeys.projectAll(orgId, projectId),
      });
    },
  });
}
