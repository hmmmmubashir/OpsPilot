import type { ProjectDocumentListParams } from "@/types/document";
import type {
  ProjectIngestionJobListParams,
  RepositorySyncJobListParams,
  SyncedRepositoryFileListParams,
} from "@/types/ingestion";

export const documentKeys = {
  projectAll: (orgId: string, projectId: string) =>
    ["organizations", orgId, "projects", projectId, "documents"] as const,
  projectList: (orgId: string, projectId: string, params: ProjectDocumentListParams) =>
    ["organizations", orgId, "projects", projectId, "documents", "list", params] as const,
  detail: (
    orgId: string,
    projectId: string,
    documentId: string,
    includePreview = false,
  ) =>
    [
      "organizations",
      orgId,
      "projects",
      projectId,
      "documents",
      documentId,
      { includePreview },
    ] as const,
};

export const ingestionJobKeys = {
  projectAll: (orgId: string, projectId: string) =>
    ["organizations", orgId, "projects", projectId, "ingestion-jobs"] as const,
  projectList: (orgId: string, projectId: string, params: ProjectIngestionJobListParams) =>
    ["organizations", orgId, "projects", projectId, "ingestion-jobs", "list", params] as const,
  detail: (orgId: string, projectId: string, jobId: string) =>
    ["organizations", orgId, "projects", projectId, "ingestion-jobs", jobId] as const,
};

export const repositorySyncKeys = {
  repoJobsAll: (orgId: string, projectId: string, repoId: string) =>
    ["organizations", orgId, "projects", projectId, "repositories", repoId, "jobs"] as const,
  repoJobsList: (
    orgId: string,
    projectId: string,
    repoId: string,
    params: RepositorySyncJobListParams,
  ) =>
    [
      "organizations",
      orgId,
      "projects",
      projectId,
      "repositories",
      repoId,
      "jobs",
      params,
    ] as const,
  repoJobDetail: (orgId: string, projectId: string, repoId: string, jobId: string) =>
    [
      "organizations",
      orgId,
      "projects",
      projectId,
      "repositories",
      repoId,
      "jobs",
      "detail",
      jobId,
    ] as const,
  repoFilesAll: (orgId: string, projectId: string, repoId: string) =>
    ["organizations", orgId, "projects", projectId, "repositories", repoId, "files"] as const,
  repoFilesList: (
    orgId: string,
    projectId: string,
    repoId: string,
    params: SyncedRepositoryFileListParams,
  ) =>
    [
      "organizations",
      orgId,
      "projects",
      projectId,
      "repositories",
      repoId,
      "files",
      params,
    ] as const,
};
