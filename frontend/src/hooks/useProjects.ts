import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { organizationKeys } from "@/hooks/useOrganizations";
import * as projectService from "@/services/projectService";
import type {
  Project,
  ProjectCreatePayload,
  ProjectListParams,
  ProjectListResponse,
  ProjectUpdatePayload,
} from "@/types/project";

export const projectKeys = {
  all: (orgId: string) => ["organizations", orgId, "projects"] as const,
  list: (orgId: string, params: ProjectListParams) =>
    ["organizations", orgId, "projects", "list", params] as const,
  detail: (orgId: string, projectId: string) =>
    ["organizations", orgId, "projects", "detail", projectId] as const,
};

export function useProjects(orgId: string | null, params: ProjectListParams = {}) {
  return useQuery<ProjectListResponse, Error>({
    queryKey: projectKeys.list(orgId ?? "none", params),
    queryFn: ({ signal }) => projectService.listProjects(orgId!, params, signal),
    enabled: Boolean(orgId),
    staleTime: 15_000,
  });
}

export function useProjectDetail(orgId: string | null, projectId: string | undefined) {
  return useQuery<Project, Error>({
    queryKey: projectKeys.detail(orgId ?? "none", projectId ?? "none"),
    queryFn: ({ signal }) => projectService.getProject(orgId!, projectId!, signal),
    enabled: Boolean(orgId && projectId),
    retry: false,
    staleTime: 15_000,
  });
}

export function useCreateProject(orgId: string) {
  const queryClient = useQueryClient();

  return useMutation<Project, Error, ProjectCreatePayload>({
    mutationFn: (payload) => projectService.createProject(orgId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: projectKeys.all(orgId) });
      queryClient.invalidateQueries({ queryKey: organizationKeys.all });
      queryClient.invalidateQueries({ queryKey: organizationKeys.detail(orgId) });
    },
  });
}

export function useUpdateProject(orgId: string, projectId: string) {
  const queryClient = useQueryClient();

  return useMutation<Project, Error, ProjectUpdatePayload>({
    mutationFn: (payload) => projectService.updateProject(orgId, projectId, payload),
    onSuccess: (updated) => {
      queryClient.setQueryData(projectKeys.detail(orgId, projectId), updated);
      queryClient.invalidateQueries({ queryKey: projectKeys.all(orgId) });
    },
  });
}

export function useDeleteProject(orgId: string) {
  const queryClient = useQueryClient();

  return useMutation<void, Error, string>({
    mutationFn: (projectId) => projectService.deleteProject(orgId, projectId),
    onSuccess: (_, projectId) => {
      queryClient.removeQueries({ queryKey: projectKeys.detail(orgId, projectId) });
      queryClient.invalidateQueries({ queryKey: projectKeys.all(orgId) });
      queryClient.invalidateQueries({ queryKey: organizationKeys.all });
      queryClient.invalidateQueries({ queryKey: organizationKeys.detail(orgId) });
    },
  });
}
