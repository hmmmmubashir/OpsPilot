import { useEffect } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MotionConfig } from "framer-motion";
import { RouterProvider } from "react-router-dom";

import { AUTH_QUERY_KEY } from "@/hooks/useAuth";
import { router } from "@/router";
import { registerUnauthorizedHandler } from "@/services/apiClient";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

export function App() {
  useEffect(() => {
    registerUnauthorizedHandler(() => {
      useWorkspaceStore.getState().clearActiveOrganization();
      queryClient.setQueryData(AUTH_QUERY_KEY, null);
      queryClient.removeQueries({ queryKey: ["organizations"] });
    });
    return () => registerUnauthorizedHandler(null);
  }, []);

  return (
    <QueryClientProvider client={queryClient}>
      <MotionConfig reducedMotion="user">
        <RouterProvider router={router} />
      </MotionConfig>
    </QueryClientProvider>
  );
}

export default App;
