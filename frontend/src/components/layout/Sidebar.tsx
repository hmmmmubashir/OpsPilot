import { useEffect } from "react";
import { NavLink } from "react-router-dom";
import { Building2, ChevronLeft, ChevronRight, X } from "lucide-react";

import { NAV_ITEMS } from "@/components/layout/navigation";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { useCurrentUser } from "@/hooks/useAuth";
import { cn } from "@/lib/utils";
import { useUiStore } from "@/stores/useUiStore";

function SidebarContent({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const { data: user } = useCurrentUser();
  const primaryOrg = user?.organizations[0] ?? null;
  return (
    <div className="flex h-full flex-col bg-[var(--bg-surface)]">
      {/* Brand header */}
      <div
        className={cn(
          "flex h-14 items-center border-b border-[var(--border-subtle)] px-3",
          collapsed ? "justify-center" : "justify-between px-4",
        )}
      >
        <NavLink
          to="/"
          onClick={onNavigate}
          className="flex items-center gap-2.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)] rounded-md"
        >
          <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-sky-500/30 bg-sky-500/15 font-mono text-xs font-semibold text-sky-400">
            OP
          </span>
          {!collapsed && (
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span className="text-sm font-semibold tracking-tight text-[var(--text-primary)]">
                  OpsPilot
                </span>
                <Badge variant="secondary" className="font-mono text-[10px]">
                  v0.1
                </Badge>
              </div>
              <p className="truncate text-[11px] text-[var(--text-muted)]">
                Investigation Engine
              </p>
            </div>
          )}
        </NavLink>
      </div>

      {/* Active Workspace / Organization */}
      <div className={cn("p-3", collapsed && "px-2")}>
        <div
          title={primaryOrg ? `${primaryOrg.organization_name} (${primaryOrg.role})` : "Workspace"}
          className={cn(
            "flex items-center gap-2.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]/70 px-2.5 py-2",
            collapsed && "justify-center px-0",
          )}
        >
          <Building2 className="h-4 w-4 shrink-0 text-sky-400" aria-hidden="true" />
          {!collapsed && (
            <div className="min-w-0 flex-1">
              <p className="truncate text-xs font-medium text-[var(--text-primary)]">
                {primaryOrg ? primaryOrg.organization_name : "Personal Workspace"}
              </p>
              <p className="truncate font-mono text-[10px] text-[var(--text-muted)]">
                {primaryOrg ? `role: ${primaryOrg.role}` : "No organization"}
              </p>
            </div>
          )}
        </div>
      </div>

      <Separator />

      {/* Navigation links */}
      <nav aria-label="Main navigation" className="flex-1 space-y-1 overflow-y-auto px-2.5 py-3">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          return (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.to === "/"}
              onClick={onNavigate}
              title={collapsed ? item.label : undefined}
              aria-label={item.label}
              className={({ isActive }) =>
                cn(
                  "group flex items-center gap-3 rounded-md px-2.5 py-2 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]",
                  collapsed && "justify-center px-0",
                  isActive
                    ? "bg-[var(--accent-subtle)] text-sky-300 ring-1 ring-sky-500/20"
                    : "text-[var(--text-secondary)] hover:bg-[var(--bg-surface-elevated)] hover:text-[var(--text-primary)]",
                )
              }
            >
              <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
              {!collapsed && <span className="truncate">{item.label}</span>}
            </NavLink>
          );
        })}
      </nav>

      {/* Footer note */}
      {!collapsed && (
        <div className="border-t border-[var(--border-subtle)] px-4 py-3">
          <p className="font-mono text-[10px] tracking-wide text-[var(--text-muted)] uppercase">
            Local Zero-Cost Mode
          </p>
        </div>
      )}
    </div>
  );
}

export function Sidebar() {
  const { sidebarCollapsed, mobileNavOpen, toggleSidebar, setMobileNavOpen } = useUiStore();

  useEffect(() => {
    if (!mobileNavOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileNavOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mobileNavOpen, setMobileNavOpen]);

  return (
    <>
      {/* Desktop rail */}
      <aside
        aria-label="Desktop sidebar"
        className={cn(
          "relative hidden shrink-0 border-r border-[var(--border-subtle)] transition-[width] duration-200 md:block",
          sidebarCollapsed ? "w-[68px]" : "w-60",
        )}
      >
        <SidebarContent collapsed={sidebarCollapsed} />
        <Button
          type="button"
          variant="secondary"
          size="icon"
          onClick={toggleSidebar}
          aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          className="absolute top-16 -right-3 z-20 h-6 w-6 rounded-full shadow-md"
        >
          {sidebarCollapsed ? (
            <ChevronRight className="h-3.5 w-3.5" />
          ) : (
            <ChevronLeft className="h-3.5 w-3.5" />
          )}
        </Button>
      </aside>

      {/* Mobile drawer */}
      {mobileNavOpen && (
        <div className="fixed inset-0 z-40 flex md:hidden" role="dialog" aria-modal="true" aria-label="Navigation menu">
          <div
            className="fixed inset-0 bg-black/70 backdrop-blur-xs"
            onClick={() => setMobileNavOpen(false)}
          />
          <aside className="relative z-50 flex w-64 max-w-[80vw] flex-col border-r border-[var(--border-strong)] bg-[var(--bg-surface)]">
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-label="Close navigation menu"
              onClick={() => setMobileNavOpen(false)}
              className="absolute top-3 right-3 z-10"
            >
              <X className="h-4 w-4" />
            </Button>
            <SidebarContent collapsed={false} onNavigate={() => setMobileNavOpen(false)} />
          </aside>
        </div>
      )}
    </>
  );
}
