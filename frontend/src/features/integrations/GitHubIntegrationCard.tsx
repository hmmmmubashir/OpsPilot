import {
  AlertCircle,
  ExternalLink,
  FolderGit2,
  GitBranch,
  RefreshCw,
  Shield,
  Unplug,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { IntegrationStatusBadge } from "@/features/integrations/IntegrationStatusBadge";
import { formatGitHubIntegrationError } from "@/features/integrations/formatGitHubError";
import { useRefreshIntegration } from "@/hooks/useIntegrations";
import type { Integration } from "@/types/integration";

interface GitHubIntegrationCardProps {
  orgId: string;
  integration: Integration;
  canManage: boolean;
  onRequestDisconnect: (integration: Integration) => void;
}

function getManageOnGitHubUrl(integration: Integration): string {
  if (integration.external_account_type === "Organization") {
    return `https://github.com/organizations/${encodeURIComponent(
      integration.external_account_login,
    )}/settings/installations/${integration.installation_id}`;
  }
  return `https://github.com/settings/installations/${integration.installation_id}`;
}

export function GitHubIntegrationCard({
  orgId,
  integration,
  canManage,
  onRequestDisconnect,
}: GitHubIntegrationCardProps) {
  const refreshMutation = useRefreshIntegration(orgId);

  const permissionEntries = Object.entries(integration.permissions);
  const validatedLabel = integration.last_validated_at
    ? new Date(integration.last_validated_at).toLocaleString(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
      })
    : "Not validated yet";

  async function handleRefresh() {
    try {
      await refreshMutation.mutateAsync(integration.id);
    } catch {
      // Displayed via refreshMutation.error
    }
  }

  return (
    <Card className="flex flex-col">
      <CardHeader className="flex flex-row items-start justify-between gap-3 space-y-0">
        <div className="flex min-w-0 items-start gap-3">
          <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5 text-sky-400">
            <GitBranch className="h-5 w-5" aria-hidden="true" />
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <CardTitle className="truncate">@{integration.external_account_login}</CardTitle>
              <Badge variant="secondary">{integration.external_account_type}</Badge>
            </div>
            <CardDescription className="mt-1 font-mono text-[11px]">
              Installation #{integration.installation_id} ·{" "}
              {integration.repository_selection === "all" ? "All repositories" : "Selected repositories"}
            </CardDescription>
          </div>
        </div>
        <IntegrationStatusBadge status={integration.status} />
      </CardHeader>

      <CardContent className="flex-1 space-y-4">
        {refreshMutation.error && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
            <span>{formatGitHubIntegrationError(refreshMutation.error)}</span>
          </div>
        )}

        {(integration.status === "revoked" || integration.status === "suspended") && (
          <div
            role="status"
            className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2.5 text-xs text-amber-200"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
            <span>
              {integration.status === "revoked"
                ? "This GitHub App installation was removed or revoked on GitHub. Reconnect GitHub to restore repository discovery."
                : "This installation is suspended on GitHub. Unsuspend it in GitHub settings and click Refresh."}
            </span>
          </div>
        )}

        <div className="grid gap-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-xs sm:grid-cols-2">
          <div>
            <p className="text-[11px] text-[var(--text-muted)]">Linked Repositories</p>
            <p className="mt-1 inline-flex items-center gap-1.5 font-mono text-sm font-medium text-[var(--text-primary)]">
              <FolderGit2 className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
              {integration.repository_count}
            </p>
          </div>
          <div>
            <p className="text-[11px] text-[var(--text-muted)]">Last Validated</p>
            <p className="mt-1 text-xs text-[var(--text-primary)]">{validatedLabel}</p>
          </div>
        </div>

        <div className="space-y-1.5">
          <p className="inline-flex items-center gap-1.5 text-[11px] font-medium text-[var(--text-secondary)]">
            <Shield className="h-3.5 w-3.5 text-[var(--text-muted)]" aria-hidden="true" />
            Granted Permissions
          </p>
          <div className="flex flex-wrap gap-1.5">
            {permissionEntries.length > 0 ? (
              permissionEntries.map(([scope, level]) => (
                <Badge key={scope} variant="secondary" className="font-mono text-[10px]">
                  {scope}: {level}
                </Badge>
              ))
            ) : (
              <span className="text-xs text-[var(--text-muted)]">None reported</span>
            )}
          </div>
        </div>
      </CardContent>

      <CardFooter className="flex-wrap justify-between gap-2">
        <a
          href={getManageOnGitHubUrl(integration)}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
        >
          Manage on GitHub
          <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
        </a>

        {canManage ? (
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={refreshMutation.isPending}
              onClick={handleRefresh}
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${refreshMutation.isPending ? "animate-spin" : ""}`}
                aria-hidden="true"
              />
              {refreshMutation.isPending ? "Refreshing..." : "Refresh"}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="text-rose-300 hover:bg-rose-500/10 hover:text-rose-200"
              onClick={() => onRequestDisconnect(integration)}
            >
              <Unplug className="h-3.5 w-3.5" aria-hidden="true" />
              Disconnect
            </Button>
          </div>
        ) : (
          <span className="text-[11px] text-[var(--text-muted)]">
            Owner or Admin required to manage
          </span>
        )}
      </CardFooter>
    </Card>
  );
}
