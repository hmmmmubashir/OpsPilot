import { useQuery } from "@tanstack/react-query";

import { fetchHealth } from "@/services/healthService";
import type { HealthResponse } from "@/types/api";

export function useHealthStatus() {
  return useQuery<HealthResponse, Error>({
    queryKey: ["health"],
    queryFn: ({ signal }) => fetchHealth(signal),
    staleTime: 30_000,
  });
}
