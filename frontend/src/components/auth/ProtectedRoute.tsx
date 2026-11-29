import { Navigate, Outlet, useLocation } from "react-router-dom";

import { Skeleton } from "@/components/ui/skeleton";
import { useCurrentUser } from "@/hooks/useAuth";

export function ProtectedRoute() {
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
          <Skeleton className="h-4 w-2/3" />
        </div>
      </div>
    );
  }

  if (!user) {
    return <Navigate to="/login" replace state={{ from: location }} />;
  }

  return <Outlet />;
}
