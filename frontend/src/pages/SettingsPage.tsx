import { useEffect, useState, type FormEvent } from "react";
import { AlertCircle, CheckCircle2, Trash2 } from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { DeleteOrganizationDialog } from "@/features/organizations/DeleteOrganizationDialog";
import { MembersTable } from "@/features/organizations/MembersTable";
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
import { useCurrentUser } from "@/hooks/useAuth";
import {
  useActiveOrganization,
  useOrganizationDetail,
  useUpdateOrganization,
} from "@/hooks/useOrganizations";
import { env } from "@/lib/env";
import { cn } from "@/lib/utils";

type SettingsTab = "profile" | "organization" | "members" | "appearance";

const TABS: Array<{ id: SettingsTab; label: string }> = [
  { id: "profile", label: "Profile" },
  { id: "organization", label: "Organization" },
  { id: "members", label: "Members" },
  { id: "appearance", label: "Appearance & Runtime" },
];

export function SettingsPage() {
  const { data: user } = useCurrentUser();
  const {
    organizations,
    activeOrganization,
    isLoading: orgsLoading,
  } = useActiveOrganization();

  const [activeTab, setActiveTab] = useState<SettingsTab>("profile");
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);

  const activeOrgId = activeOrganization?.id ?? null;
  const orgDetailQuery = useOrganizationDetail(activeOrgId);
  const updateOrgMutation = useUpdateOrganization(activeOrgId ?? "");

  const [orgName, setOrgName] = useState("");
  const [orgSlug, setOrgSlug] = useState("");
  const [orgValidationError, setOrgValidationError] = useState<string | null>(null);
  const [orgSavedMessage, setOrgSavedMessage] = useState<string | null>(null);

  useEffect(() => {
    setOrgValidationError(null);
    setOrgSavedMessage(null);
  }, [activeOrgId]);

  useEffect(() => {
    const detail = orgDetailQuery.data;
    if (detail) {
      setOrgName(detail.name);
      setOrgSlug(detail.slug);
    } else if (activeOrganization) {
      setOrgName(activeOrganization.name);
      setOrgSlug(activeOrganization.slug);
    } else {
      setOrgName("");
      setOrgSlug("");
    }
  }, [activeOrganization, orgDetailQuery.data]);

  const canEditOrganization =
    activeOrganization?.role === "owner" || activeOrganization?.role === "admin";
  const canDeleteOrganization = activeOrganization?.role === "owner";

  async function handleSaveOrganization(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!activeOrganization || !canEditOrganization) return;

    setOrgValidationError(null);
    setOrgSavedMessage(null);

    const trimmedName = orgName.trim();
    const trimmedSlug = orgSlug.trim().toLowerCase();

    if (trimmedName.length < 2) {
      setOrgValidationError("Organization name must be at least 2 characters.");
      return;
    }
    if (trimmedSlug.length < 2 || !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(trimmedSlug)) {
      setOrgValidationError(
        "Slug must use lowercase letters, numbers, and single hyphens only.",
      );
      return;
    }

    try {
      const updated = await updateOrgMutation.mutateAsync({
        name: trimmedName,
        slug: trimmedSlug,
      });
      setOrgName(updated.name);
      setOrgSlug(updated.slug);
      setOrgSavedMessage("Organization settings saved.");
    } catch {
      // Surfaced via updateOrgMutation.error
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Settings"
        description="Manage your authenticated profile, active organization settings, workspace members, and runtime configuration."
        badge={
          activeOrganization ? (
            <Badge variant="info" className="font-mono">
              {activeOrganization.slug}
            </Badge>
          ) : (
            <Badge variant="secondary">Workspace</Badge>
          )
        }
      />

      {/* Section Tabs */}
      <div
        role="tablist"
        aria-label="Settings sections"
        className="inline-flex flex-wrap gap-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-1"
      >
        {TABS.map((tab) => {
          const isSelected = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={isSelected}
              onClick={() => setActiveTab(tab.id)}
              className={cn(
                "rounded-md px-3 py-1.5 text-xs font-medium transition-colors",
                isSelected
                  ? "bg-[var(--bg-surface-elevated)] text-[var(--text-primary)] shadow-sm"
                  : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
              )}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {/* Profile Tab */}
      {activeTab === "profile" && (
        <div role="tabpanel" className="grid gap-5">
          <Card>
            <CardHeader>
              <CardTitle>Authenticated Profile &amp; Organizations</CardTitle>
              <CardDescription>
                Active user session authenticated via HttpOnly cookies and tenant memberships.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4 text-xs">
              <div className="grid gap-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-4 sm:grid-cols-2">
                <div>
                  <p className="text-[11px] text-[var(--text-muted)]">Full Name</p>
                  <p className="mt-1 text-sm font-medium text-[var(--text-primary)]">
                    {user?.full_name ?? "—"}
                  </p>
                </div>
                <div>
                  <p className="text-[11px] text-[var(--text-muted)]">Email</p>
                  <p className="mt-1 font-mono text-sm text-[var(--text-primary)]">
                    {user?.email ?? "—"}
                  </p>
                </div>
              </div>

              <div className="space-y-2">
                <p className="text-[11px] font-medium text-[var(--text-secondary)]">
                  Organization Memberships
                </p>
                {orgsLoading ? (
                  <Skeleton className="h-12 w-full rounded-md" />
                ) : organizations.length > 0 ? (
                  <div className="space-y-1.5">
                    {organizations.map((org) => (
                      <div
                        key={org.id}
                        className="flex items-center justify-between rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2"
                      >
                        <div>
                          <span className="font-medium text-[var(--text-primary)]">
                            {org.name}
                          </span>
                          <span className="ml-2 font-mono text-[11px] text-[var(--text-muted)]">
                            {org.slug}
                          </span>
                        </div>
                        <Badge variant="info" className="font-mono text-[10px]">
                          {org.role}
                        </Badge>
                      </div>
                    ))}
                  </div>
                ) : (
                  <NoOrganizationState />
                )}
              </div>
            </CardContent>
          </Card>
        </div>
      )}

      {/* Organization Tab */}
      {activeTab === "organization" && (
        <div role="tabpanel" className="space-y-5">
          {!activeOrganization ? (
            <NoOrganizationState />
          ) : (
            <>
              <Card>
                <CardHeader>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <CardTitle>Organization Profile</CardTitle>
                      <CardDescription className="mt-1">
                        Update the display name and URL slug for{" "}
                        <span className="font-medium text-[var(--text-primary)]">
                          {activeOrganization.name}
                        </span>
                        .
                      </CardDescription>
                    </div>
                    <Badge variant="secondary" className="capitalize">
                      Your role: {activeOrganization.role}
                    </Badge>
                  </div>
                </CardHeader>
                <CardContent>
                  {orgDetailQuery.isLoading ? (
                    <div className="space-y-3">
                      <Skeleton className="h-9 w-full" />
                      <Skeleton className="h-9 w-full" />
                    </div>
                  ) : (
                    <form onSubmit={handleSaveOrganization} className="space-y-4">
                      {(orgValidationError || updateOrgMutation.error) && (
                        <div
                          role="alert"
                          className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
                        >
                          <AlertCircle
                            className="mt-0.5 h-4 w-4 shrink-0 text-rose-400"
                            aria-hidden="true"
                          />
                          <span>
                            {orgValidationError ?? updateOrgMutation.error?.message}
                          </span>
                        </div>
                      )}

                      {orgSavedMessage && (
                        <div
                          role="status"
                          className="flex items-center gap-2 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200"
                        >
                          <CheckCircle2 className="h-4 w-4 text-emerald-400" aria-hidden="true" />
                          <span>{orgSavedMessage}</span>
                        </div>
                      )}

                      <div className="grid gap-4 sm:grid-cols-2">
                        <div className="space-y-1.5">
                          <label
                            htmlFor="settings-org-name"
                            className="block text-xs font-medium text-[var(--text-secondary)]"
                          >
                            Organization name
                          </label>
                          <Input
                            id="settings-org-name"
                            value={orgName}
                            onChange={(event) => setOrgName(event.target.value)}
                            disabled={!canEditOrganization || updateOrgMutation.isPending}
                          />
                        </div>

                        <div className="space-y-1.5">
                          <label
                            htmlFor="settings-org-slug"
                            className="block text-xs font-medium text-[var(--text-secondary)]"
                          >
                            Organization slug
                          </label>
                          <Input
                            id="settings-org-slug"
                            value={orgSlug}
                            onChange={(event) => setOrgSlug(event.target.value)}
                            disabled={!canEditOrganization || updateOrgMutation.isPending}
                            className="font-mono"
                          />
                        </div>
                      </div>

                      {canEditOrganization ? (
                        <div className="flex justify-end">
                          <Button
                            type="submit"
                            size="sm"
                            disabled={updateOrgMutation.isPending}
                          >
                            {updateOrgMutation.isPending ? "Saving..." : "Save changes"}
                          </Button>
                        </div>
                      ) : (
                        <p className="text-xs text-[var(--text-muted)]">
                          Only organization owners and admins can edit workspace settings.
                        </p>
                      )}
                    </form>
                  )}
                </CardContent>
              </Card>

              {canDeleteOrganization ? (
                <Card className="border-rose-500/25">
                  <CardHeader>
                    <CardTitle className="text-rose-200">Danger Zone</CardTitle>
                    <CardDescription>
                      Permanently delete this organization, its memberships, and all tenant-scoped
                      projects. Individual user accounts remain intact.
                    </CardDescription>
                  </CardHeader>
                  <CardContent className="flex flex-col items-start justify-between gap-4 sm:flex-row sm:items-center">
                    <div className="text-xs text-[var(--text-secondary)]">
                      Deleting{" "}
                      <span className="font-medium text-[var(--text-primary)]">
                        {activeOrganization.name}
                      </span>{" "}
                      requires typing its slug (
                      <code className="font-mono">{activeOrganization.slug}</code>).
                    </div>
                    <Button
                      type="button"
                      variant="destructive"
                      size="sm"
                      onClick={() => setDeleteDialogOpen(true)}
                    >
                      <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                      Delete organization
                    </Button>
                  </CardContent>
                </Card>
              ) : (
                <Card>
                  <CardHeader>
                    <CardTitle>Organization Deletion</CardTitle>
                    <CardDescription>
                      Only an organization Owner can delete{" "}
                      <span className="font-medium text-[var(--text-primary)]">
                        {activeOrganization.name}
                      </span>
                      .
                    </CardDescription>
                  </CardHeader>
                </Card>
              )}

              <DeleteOrganizationDialog
                orgId={activeOrganization.id}
                orgName={activeOrganization.name}
                orgSlug={activeOrganization.slug}
                open={deleteDialogOpen}
                onOpenChange={setDeleteDialogOpen}
              />
            </>
          )}
        </div>
      )}

      {/* Members Tab */}
      {activeTab === "members" && (
        <div role="tabpanel">
          {!activeOrganization ? (
            <NoOrganizationState />
          ) : (
            <MembersTable
              orgId={activeOrganization.id}
              orgName={activeOrganization.name}
              actorRole={activeOrganization.role}
              currentUserId={user?.id ?? ""}
            />
          )}
        </div>
      )}

      {/* Appearance & Runtime Tab */}
      {activeTab === "appearance" && (
        <div role="tabpanel" className="grid gap-5">
          <Card>
            <CardHeader>
              <CardTitle>Appearance &amp; Design System</CardTitle>
              <CardDescription>
                CSS custom-property token architecture supporting dark-first UI and future light
                mode.
              </CardDescription>
            </CardHeader>
            <CardContent className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <p className="text-sm font-medium text-[var(--text-primary)]">Primary Theme</p>
                <p className="text-xs text-[var(--text-secondary)]">
                  Dark mode active via root CSS design tokens.
                </p>
              </div>
              <Badge variant="info">Dark Mode</Badge>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Client Runtime Configuration</CardTitle>
              <CardDescription>
                Non-secret frontend environment values read from{" "}
                <code className="font-mono">env.ts</code>.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 py-3 text-xs">
                <span className="text-[var(--text-secondary)]">VITE_API_BASE_URL</span>
                <code className="font-mono text-[var(--text-primary)]">{env.apiBaseUrl}</code>
              </div>
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  );
}
