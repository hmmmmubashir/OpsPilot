import { apiClient, clearClientCsrfCache } from "@/services/apiClient";
import { ApiClientError } from "@/types/api";
import type {
  AuthStatusResponse,
  AuthenticatedUser,
  CsrfTokenResponse,
  LoginPayload,
  RegisterPayload,
} from "@/types/auth";

export async function fetchCsrfToken(): Promise<CsrfTokenResponse> {
  return apiClient.get<CsrfTokenResponse>("/api/v1/auth/csrf", {
    skipAuthRefresh: true,
    skipCsrf: true,
  });
}

export async function fetchCurrentUser(signal?: AbortSignal): Promise<AuthenticatedUser | null> {
  try {
    return await apiClient.get<AuthenticatedUser>("/api/v1/auth/me", { signal });
  } catch (error) {
    if (error instanceof ApiClientError && error.status === 401) {
      return null;
    }
    throw error;
  }
}

export async function login(payload: LoginPayload): Promise<AuthenticatedUser> {
  return apiClient.post<AuthenticatedUser>("/api/v1/auth/login", payload, {
    skipAuthRefresh: true,
  });
}

export async function register(payload: RegisterPayload): Promise<AuthenticatedUser> {
  return apiClient.post<AuthenticatedUser>("/api/v1/auth/register", payload, {
    skipAuthRefresh: true,
  });
}

export async function logout(): Promise<AuthStatusResponse> {
  try {
    return await apiClient.post<AuthStatusResponse>("/api/v1/auth/logout", undefined, {
      skipAuthRefresh: true,
    });
  } finally {
    clearClientCsrfCache();
  }
}
