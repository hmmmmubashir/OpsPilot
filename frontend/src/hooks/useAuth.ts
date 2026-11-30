import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import * as authService from "@/services/authService";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import type { AuthenticatedUser, LoginPayload, RegisterPayload } from "@/types/auth";

export const AUTH_QUERY_KEY = ["auth", "me"] as const;

export function useCurrentUser() {
  return useQuery<AuthenticatedUser | null, Error>({
    queryKey: AUTH_QUERY_KEY,
    queryFn: ({ signal }) => authService.fetchCurrentUser(signal),
    retry: false,
    staleTime: 60_000,
  });
}

export function useLogin() {
  const queryClient = useQueryClient();
  return useMutation<AuthenticatedUser, Error, LoginPayload>({
    mutationFn: authService.login,
    onSuccess: (user) => {
      queryClient.setQueryData(AUTH_QUERY_KEY, user);
    },
  });
}

export function useRegister() {
  const queryClient = useQueryClient();
  return useMutation<AuthenticatedUser, Error, RegisterPayload>({
    mutationFn: authService.register,
    onSuccess: (user) => {
      queryClient.setQueryData(AUTH_QUERY_KEY, user);
    },
  });
}

export function useLogout() {
  const queryClient = useQueryClient();
  const clearActiveOrganization = useWorkspaceStore((s) => s.clearActiveOrganization);
  return useMutation({
    mutationFn: authService.logout,
    onSuccess: () => {
      clearActiveOrganization();
      queryClient.setQueryData(AUTH_QUERY_KEY, null);
      queryClient.removeQueries({ queryKey: ["organizations"] });
    },
    onError: () => {
      clearActiveOrganization();
      queryClient.setQueryData(AUTH_QUERY_KEY, null);
      queryClient.removeQueries({ queryKey: ["organizations"] });
    },
  });
}
