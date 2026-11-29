import { apiClient } from "@/services/apiClient";
import type { HealthResponse } from "@/types/api";

export function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return apiClient.get<HealthResponse>("/api/v1/health", { signal });
}
