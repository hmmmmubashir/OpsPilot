import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import {
  AlertCircle,
  Building2,
  Check,
  ChevronsUpDown,
  Plus,
  RefreshCw,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { CreateOrganizationDialog } from "@/features/organizations/CreateOrganizationDialog";
import { useActiveOrganization } from "@/hooks/useOrganizations";
import { cn } from "@/lib/utils";

interface OrganizationSwitcherProps {
  collapsed: boolean;
  onSelect?: () => void;
}

export function OrganizationSwitcher({ collapsed, onSelect }: OrganizationSwitcherProps) {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const {
    organizations,
    activeOrganization,
    setActiveOrganizationId,
    isLoading,
    isError,
    refetch,
  } = useActiveOrganization();

  const [menuOpen, setMenuOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!menuOpen) return;
    function handlePointerDown(event: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setMenuOpen(false);
      }
    }
    document.addEventListener("mousedown", handlePointerDown);
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [menuOpen]);

  function handleSelectOrg(orgId: string) {
    setActiveOrganizationId(orgId);
    setMenuOpen(false);
    // Avoid stale 404 on a project detail route belonging to the previous org.
    if (/^\/projects\/[^/]+/.test(pathname)) {
      navigate("/projects");
    }
    onSelect?.();
  }

  if (isLoading) {
    return (
      <div className={cn("p-3", collapsed && "px-2")} aria-label="Loading organizations">
        <Skeleton className={cn("h-11 w-full", collapsed && "mx-auto w-10")} />
      </div>
    );
  }

  if (isError) {
    return (
      <div className={cn("p-3", collapsed && "px-2")}>
        <div
          className={cn(
            "flex items-center justify-between gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-2.5 py-2 text-xs text-rose-200",
            collapsed && "justify-center px-0",
          )}
        >
          {!collapsed && (
            <span className="flex items-center gap-1.5 truncate">
              <AlertCircle className="h-3.5 w-3.5 shrink-0 text-rose-400" aria-hidden="true" />
              Failed to load orgs
            </span>
          )}
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="h-6 w-6 shrink-0 text-rose-200"
            aria-label="Retry loading organizations"
            onClick={() => refetch()}
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </Button>
        </div>
      </div>
    );
  }

  if (!activeOrganization) {
    return (
      <>
        <div className={cn("p-3", collapsed && "px-2")}>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => setCreateOpen(true)}
            aria-label="Create organization"
            className={cn("w-full justify-start gap-2", collapsed && "justify-center px-0")}
          >
            <Plus className="h-4 w-4 shrink-0 text-sky-400" aria-hidden="true" />
            {!collapsed && <span className="truncate">Create organization</span>}
          </Button>
        </div>
        <CreateOrganizationDialog open={createOpen} onOpenChange={setCreateOpen} />
      </>
    );
  }

  return (
    <>
      <div ref={containerRef} className={cn("relative p-3", collapsed && "px-2")}>
        <button
          type="button"
          aria-label="Switch organization"
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          onClick={() => setMenuOpen((prev) => !prev)}
          title={
            collapsed
              ? `${activeOrganization.name} (${activeOrganization.role})`
              : "Switch organization"
          }
          className={cn(
            "flex w-full items-center gap-2.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]/70 px-2.5 py-2 text-left transition-colors hover:border-[var(--border-strong)] hover:bg-[var(--bg-surface-elevated)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]",
            collapsed && "justify-center px-0",
          )}
        >
          <Building2 className="h-4 w-4 shrink-0 text-sky-400" aria-hidden="true" />
          {!collapsed && (
            <>
              <div className="min-w-0 flex-1">
                <p className="truncate text-xs font-medium text-[var(--text-primary)]">
                  {activeOrganization.name}
                </p>
                <p className="truncate font-mono text-[10px] text-[var(--text-muted)]">
                  {activeOrganization.role} · {activeOrganization.project_count}{" "}
                  {activeOrganization.project_count === 1 ? "project" : "projects"}
                </p>
              </div>
              <ChevronsUpDown
                className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]"
                aria-hidden="true"
              />
            </>
          )}
        </button>

        {menuOpen && (
          <div
            role="menu"
            aria-label="Organizations"
            className={cn(
              "absolute top-full z-40 mt-1 w-64 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] p-1.5 shadow-2xl",
              collapsed ? "left-2" : "left-3 right-3 w-auto min-w-56",
            )}
          >
            <p className="px-2 py-1 text-[10px] font-medium tracking-wider text-[var(--text-muted)] uppercase">
              Organizations
            </p>

            <div className="max-h-56 space-y-0.5 overflow-y-auto">
              {organizations.map((org) => {
                const isSelected = org.id === activeOrganization.id;
                return (
                  <button
                    key={org.id}
                    type="button"
                    role="menuitem"
                    onClick={() => handleSelectOrg(org.id)}
                    className={cn(
                      "flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]",
                      isSelected
                        ? "bg-[var(--accent-subtle)] text-sky-200"
                        : "text-[var(--text-secondary)] hover:bg-[var(--bg-surface-elevated)] hover:text-[var(--text-primary)]",
                    )}
                  >
                    <div className="min-w-0 flex-1">
                      <p className="truncate font-medium">{org.name}</p>
                      <p className="truncate font-mono text-[10px] text-[var(--text-muted)]">
                        {org.slug}
                      </p>
                    </div>
                    <div className="flex shrink-0 items-center gap-1.5">
                      <Badge variant="secondary" className="font-mono text-[10px]">
                        {org.role}
                      </Badge>
                      {isSelected && <Check className="h-3.5 w-3.5 text-sky-400" />}
                    </div>
                  </button>
                );
              })}
            </div>

            <div className="mt-1.5 border-t border-[var(--border-subtle)] pt-1.5">
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenuOpen(false);
                  setCreateOpen(true);
                }}
                className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-xs font-medium text-sky-300 transition-colors hover:bg-[var(--bg-surface-elevated)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
              >
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Create organization</span>
              </button>
            </div>
          </div>
        )}
      </div>

      <CreateOrganizationDialog open={createOpen} onOpenChange={setCreateOpen} />
    </>
  );
}
