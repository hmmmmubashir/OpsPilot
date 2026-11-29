import { Navigate, Outlet, useLocation } from "react-router-dom";

import { Skeleton } from "@/components/ui/skeleton";
import { useCurrentUser } from "@/hooks/useAuth";

export function GuestOnlyRoute() {
  const location = useLocation();
  const { data: user, isLoading } = useCurrentUser();

  if (isLoading) {
    return (
      <div
        aria-label="Checking session"
        className="flex min-h-screen items-center justify-center bg-[var(--bg-canvas)] p-6"
      >
        <div className="w-full max-w-sm space-y-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-6">
          <Skeleton className="h-5 w-36" />
          <Skeleton className="h-4 w-full" />
        </div>
      </div>
    );
  }

  if (user) {
    const state = location.state as { from?: { pathname?: string } } | null;
    const redirectTo = state?.from?.pathname || "/";
    return <Navigate to={redirectTo} replace />;
  }

  return <Outlet />;
}
