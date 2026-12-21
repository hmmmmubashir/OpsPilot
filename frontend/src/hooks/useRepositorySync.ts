import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { documentKeys, ingestionJobKeys, repositorySyncKeys } from "@/hooks/ingestionKeys";
import { integrationKeys } from "@/hooks/useIntegrations";
import { repositoryKeys } from "@/hooks/useRepositories";
import * as ingestionService from "@/services/ingestionService";
import {
  isActiveIngestionStatus,
  type IngestionJob,
  type IngestionJobListResponse,
  type RepositorySyncJobListParams,
  type SyncedRepositoryFileListParams,
  type SyncedRepositoryFileListResponse,
} from "@/types/ingestion";

export { repositorySyncKeys };

const SYNC_POLL_INTERVAL_MS = 2500;

export function useRepositorySyncJobs(
  orgId: string | null,
  projectId: string | undefined,
  repoId: string | null,
  params: RepositorySyncJobListParams = {},
  enabled = true,
) {
  const queryClient = useQueryClient();
  const prevActiveIdsRef = useRef<Set<string>>(new Set());

  const query = useQuery<IngestionJobListResponse, Error>({
    queryKey: repositorySyncKeys.repoJobsList(
      orgId ?? "none",
      projectId ?? "none",
      repoId ?? "none",
      params,
    ),
    queryFn: ({ signal }) =>
      ingestionService.listRepositorySyncJobs(orgId!, projectId!, repoId!, params, signal),
    enabled: Boolean(orgId && projectId && repoId && enabled),
    staleTime: 5_000,
    refetchIntervalInBackground: false,
    refetchInterval: (q) => {
      const items = q.state.data?.items;
      if (!items) return false;
      return items.some((job) => isActiveIngestionStatus(job.status))
        ? SYNC_POLL_INTERVAL_MS
        : false;
    },
  });

  useEffect(() => {
    prevActiveIdsRef.current = new Set();
  }, [orgId, projectId, repoId]);

  useEffect(() => {
    if (!orgId || !projectId || !repoId || !query.data) return;

    const currentActive = new Set(
      query.data.items.filter((j) => isActiveIngestionStatus(j.status)).map((j) => j.id),
    );
    let anyFinished = false;
    for (const prevId of prevActiveIdsRef.current) {
      if (!currentActive.has(prevId)) {
        anyFinished = true;
        break;
      }
    }

    if (anyFinished) {
      queryClient.invalidateQueries({
        queryKey: repositorySyncKeys.repoFilesAll(orgId, projectId, repoId),
      });
      queryClient.invalidateQueries({
        queryKey: repositoryKeys.projectAll(orgId, projectId),
      });
      queryClient.invalidateQueries({
        queryKey: repositoryKeys.orgAll(orgId),
      });
      queryClient.invalidateQueries({
        queryKey: ingestionJobKeys.projectAll(orgId, projectId),
      });
      queryClient.invalidateQueries({
        queryKey: documentKeys.projectAll(orgId, projectId),
      });
    }

    prevActiveIdsRef.current = currentActive;
  }, [orgId, projectId, repoId, query.data, queryClient]);

  return query;
}

export function useRepositorySyncJob(
  orgId: string | null,
  projectId: string | undefined,
  repoId: string | null,
  jobId: string | null,
) {
  return useQuery<IngestionJob, Error>({
    queryKey: repositorySyncKeys.repoJobDetail(
      orgId ?? "none",
      projectId ?? "none",
      repoId ?? "none",
      jobId ?? "none",
    ),
    queryFn: ({ signal }) =>
      ingestionService.getRepositorySyncJob(orgId!, projectId!, repoId!, jobId!, signal),
    enabled: Boolean(orgId && projectId && repoId && jobId),
    staleTime: 2_000,
    refetchIntervalInBackground: false,
    refetchInterval: (q) => {
      const status = q.state.data?.status;
      return status && isActiveIngestionStatus(status) ? SYNC_POLL_INTERVAL_MS : false;
    },
  });
}

export function useTriggerRepositorySync(orgId: string, projectId: string) {
  const queryClient = useQueryClient();

  return useMutation<IngestionJob, Error, { repoId: string; force?: boolean }>({
    mutationFn: ({ repoId, force = false }) =>
      ingestionService.triggerRepositorySync(orgId, projectId, repoId, { force }),
    onSuccess: (_, variables) => {
      queryClient.invalidateQueries({
        queryKey: repositorySyncKeys.repoJobsAll(orgId, projectId, variables.repoId),
      });
      queryClient.invalidateQueries({
        queryKey: ingestionJobKeys.projectAll(orgId, projectId),
      });
      queryClient.invalidateQueries({
        queryKey: repositoryKeys.projectAll(orgId, projectId),
      });
      queryClient.invalidateQueries({
        queryKey: repositoryKeys.orgAll(orgId),
      });
    },
    onError: () => {
      // Upstream revoked/suspended checks may update Integration status on backend.
      queryClient.invalidateQueries({ queryKey: integrationKeys.all(orgId) });
    },
  });
}

export function useSyncedRepositoryFiles(
  orgId: string | null,
  projectId: string | undefined,
  repoId: string | null,
  params: SyncedRepositoryFileListParams = {},
  enabled = true,
) {
  return useQuery<SyncedRepositoryFileListResponse, Error>({
    queryKey: repositorySyncKeys.repoFilesList(
      orgId ?? "none",
      projectId ?? "none",
      repoId ?? "none",
      params,
    ),
    queryFn: ({ signal }) =>
      ingestionService.listSyncedRepositoryFiles(orgId!, projectId!, repoId!, params, signal),
    enabled: Boolean(orgId && projectId && repoId && enabled),
    staleTime: 10_000,
  });
}
