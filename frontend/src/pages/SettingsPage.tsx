import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useCurrentUser } from "@/hooks/useAuth";
import { env } from "@/lib/env";

export function SettingsPage() {
  const { data: user } = useCurrentUser();

  return (
    <div className="space-y-6">
      <PageHeader
        title="Settings"
        description="Authenticated user profile, organization memberships, theme, and runtime environment settings."
        badge={<Badge variant="secondary">Workspace</Badge>}
      />

      <div className="grid gap-5">
        <Card>
          <CardHeader>
            <CardTitle>Authenticated Profile &amp; Organizations</CardTitle>
            <CardDescription>
              Active user session authenticated via HttpOnly cookies and tenant memberships.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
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

            {user && user.organizations.length > 0 && (
              <div className="space-y-2">
                <p className="text-[11px] font-medium text-[var(--text-secondary)]">
                  Memberships
                </p>
                <div className="space-y-1.5">
                  {user.organizations.map((org) => (
                    <div
                      key={org.organization_id}
                      className="flex items-center justify-between rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2"
                    >
                      <div>
                        <span className="font-medium text-[var(--text-primary)]">
                          {org.organization_name}
                        </span>
                        <span className="ml-2 font-mono text-[11px] text-[var(--text-muted)]">
                          {org.organization_slug}
                        </span>
                      </div>
                      <Badge variant="info" className="font-mono text-[10px]">
                        {org.role}
                      </Badge>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </CardContent>
        </Card>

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
              Non-secret frontend environment values read from <code className="font-mono">env.ts</code>.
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
    </div>
  );
}
