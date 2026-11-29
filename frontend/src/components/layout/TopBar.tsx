import { useLocation, useNavigate } from "react-router-dom";
import { LogOut, Menu, UserRound } from "lucide-react";

import { NAV_ITEMS } from "@/components/layout/navigation";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { StatusIndicator } from "@/components/ui/status-indicator";
import { useCurrentUser, useLogout } from "@/hooks/useAuth";
import { useHealthStatus } from "@/hooks/useHealthStatus";
import { useUiStore } from "@/stores/useUiStore";

export function TopBar() {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const { setMobileNavOpen } = useUiStore();
  const healthQuery = useHealthStatus();
  const { data: user } = useCurrentUser();
  const logoutMutation = useLogout();

  const currentNav =
    NAV_ITEMS.find((item) => (item.to === "/" ? pathname === "/" : pathname.startsWith(item.to))) ??
    null;

  const healthTone = healthQuery.isLoading
    ? "active"
    : healthQuery.isError
      ? "error"
      : "healthy";
  const healthLabel = healthQuery.isLoading
    ? "Checking API"
    : healthQuery.isError
      ? "API Unreachable"
      : `API ${healthQuery.data?.status ?? "ok"}`;

  async function handleLogout() {
    await logoutMutation.mutateAsync();
    navigate("/login", { replace: true });
  }

  return (
    <header className="flex h-14 shrink-0 items-center justify-between border-b border-[var(--border-subtle)] bg-[var(--bg-surface)]/80 px-4 backdrop-blur-xs md:px-6">
      <div className="flex min-w-0 items-center gap-3">
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="md:hidden"
          aria-label="Open navigation menu"
          onClick={() => setMobileNavOpen(true)}
        >
          <Menu className="h-4 w-4" />
        </Button>

        <div className="min-w-0">
          <div className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
            <span className="font-mono">opspilot</span>
            <span>/</span>
            <span className="truncate font-medium text-[var(--text-primary)]">
              {currentNav ? currentNav.label : "Not Found"}
            </span>
          </div>
        </div>
      </div>

      <div className="flex items-center gap-3">
        <div className="hidden rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 py-1 sm:block">
          <StatusIndicator
            tone={healthTone}
            label={healthLabel}
            pulse={healthQuery.isLoading}
          />
        </div>

        <Dialog>
          <DialogTrigger asChild>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              className="gap-2 pl-2 pr-3"
              aria-label="User account menu"
            >
              <span className="flex h-5 w-5 items-center justify-center rounded-full bg-sky-500/15 text-sky-300">
                <UserRound className="h-3.5 w-3.5" aria-hidden="true" />
              </span>
              <span className="hidden max-w-36 truncate text-xs sm:inline">
                {user?.full_name ?? "Account"}
              </span>
            </Button>
          </DialogTrigger>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{user?.full_name ?? "Authenticated User"}</DialogTitle>
              <DialogDescription>{user?.email}</DialogDescription>
            </DialogHeader>

            <div className="mt-3 space-y-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-xs">
              <p className="font-medium text-[var(--text-primary)]">Organization Memberships</p>
              {user && user.organizations.length > 0 ? (
                <ul className="space-y-1.5">
                  {user.organizations.map((org) => (
                    <li
                      key={org.organization_id}
                      className="flex items-center justify-between text-[var(--text-secondary)]"
                    >
                      <span className="truncate">{org.organization_name}</span>
                      <Badge variant="info" className="font-mono text-[10px]">
                        {org.role}
                      </Badge>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-[var(--text-muted)]">No organization memberships.</p>
              )}
            </div>

            <DialogFooter>
              <Button
                type="button"
                variant="destructive"
                size="sm"
                onClick={handleLogout}
                disabled={logoutMutation.isPending}
              >
                <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
                {logoutMutation.isPending ? "Signing out..." : "Sign out"}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </div>
    </header>
  );
}
