import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { documentKeys, ingestionJobKeys, repositorySyncKeys } from "@/hooks/ingestionKeys";
import { repositoryKeys } from "@/hooks/useRepositories";
import * as ingestionService from "@/services/ingestionService";
import {
  isActiveIngestionStatus,
  type IngestionJob,
  type IngestionJobListResponse,
  type ProjectIngestionJobListParams,
} from "@/types/ingestion";

export { ingestionJobKeys };

export const INGESTION_POLL_INTERVAL_MS = 2500;

export function useProjectIngestionJobs(
  orgId: string | null,
  projectId: string | undefined,
  params: ProjectIngestionJobListParams = {},
) {
  const queryClient = useQueryClient();
  const prevActiveIdsRef = useRef<Set<string>>(new Set());

  const query = useQuery<IngestionJobListResponse, Error>({
    queryKey: ingestionJobKeys.projectList(orgId ?? "none", projectId ?? "none", params),
    queryFn: ({ signal }) =>
      ingestionService.listProjectIngestionJobs(orgId!, projectId!, params, signal),
    enabled: Boolean(orgId && projectId),
    staleTime: 5_000,
    refetchIntervalInBackground: false,
    refetchInterval: (q) => {
      const items = q.state.data?.items;
      if (!items) return false;
      return items.some((job) => isActiveIngestionStatus(job.status))
        ? INGESTION_POLL_INTERVAL_MS
        : false;
    },
  });

  useEffect(() => {
    prevActiveIdsRef.current = new Set();
  }, [orgId, projectId]);

  useEffect(() => {
    if (!orgId || !projectId || !query.data) return;

    const currentActive = new Set(
      query.data.items.filter((j) => isActiveIngestionStatus(j.status)).map((j) => j.id),
    );
    const completedRepoIds = new Set<string>();
    let hasCompletedDoc = false;
    let anyFinished = false;

    for (const prevId of prevActiveIdsRef.current) {
      if (!currentActive.has(prevId)) {
        anyFinished = true;
        const job = query.data.items.find((j) => j.id === prevId);
        if (job?.job_type === "repo_sync" && job.repository_id) {
          completedRepoIds.add(job.repository_id);
        } else if (job?.job_type === "doc_extract") {
          hasCompletedDoc = true;
        }
      }
    }

    if (anyFinished) {
      queryClient.invalidateQueries({ queryKey: documentKeys.projectAll(orgId, projectId) });
      queryClient.invalidateQueries({ queryKey: repositoryKeys.projectAll(orgId, projectId) });
      queryClient.invalidateQueries({ queryKey: repositoryKeys.orgAll(orgId) });
      for (const repoId of completedRepoIds) {
        queryClient.invalidateQueries({
          queryKey: repositorySyncKeys.repoJobsAll(orgId, projectId, repoId),
        });
        queryClient.invalidateQueries({
          queryKey: repositorySyncKeys.repoFilesAll(orgId, projectId, repoId),
        });
      }
      if (!hasCompletedDoc && completedRepoIds.size === 0) {
        queryClient.invalidateQueries({ queryKey: documentKeys.projectAll(orgId, projectId) });
      }
    }

    prevActiveIdsRef.current = currentActive;
  }, [orgId, projectId, query.data, queryClient]);

  return query;
}

export function useRetryIngestionJob(orgId: string, projectId: string) {
  const queryClient = useQueryClient();

  return useMutation<IngestionJob, Error, string>({
    mutationFn: (jobId) => ingestionService.retryProjectIngestionJob(orgId, projectId, jobId),
    onSuccess: (retried) => {
      queryClient.invalidateQueries({ queryKey: ingestionJobKeys.projectAll(orgId, projectId) });
      queryClient.invalidateQueries({ queryKey: documentKeys.projectAll(orgId, projectId) });
      queryClient.invalidateQueries({ queryKey: repositoryKeys.projectAll(orgId, projectId) });
      queryClient.invalidateQueries({ queryKey: repositoryKeys.orgAll(orgId) });
      if (retried.repository_id) {
        queryClient.invalidateQueries({
          queryKey: repositorySyncKeys.repoJobsAll(orgId, projectId, retried.repository_id),
        });
      }
    },
  });
}
