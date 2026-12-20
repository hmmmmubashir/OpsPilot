import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import {
  AlertCircle,
  CheckCircle2,
  Clock,
  Database,
  GitBranch,
  Plug,
  Plus,
  RefreshCw,
} from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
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
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { DisconnectIntegrationDialog } from "@/features/integrations/DisconnectIntegrationDialog";
import { GitHubIntegrationCard } from "@/features/integrations/GitHubIntegrationCard";
import { formatGitHubIntegrationError } from "@/features/integrations/formatGitHubError";
import { NoOrganizationState } from "@/features/organizations/NoOrganizationState";
import {
  integrationKeys,
  useAuthorizeGitHub,
  useIntegrations,
} from "@/hooks/useIntegrations";
import { useActiveOrganization } from "@/hooks/useOrganizations";
import type { Integration } from "@/types/integration";

interface CallbackBanner {
  tone: "success" | "warning" | "error";
  message: string;
}

const CALLBACK_ERROR_MESSAGES: Record<string, string> = {
  InvalidOAuthStateError:
    "The GitHub authorization state expired or was already used. Please try connecting again.",
  OAuthPermissionDeniedError:
    "Authorization could not be verified for your OpsPilot account or GitHub installation.",
  installation_suspended:
    "The selected GitHub App installation is suspended on GitHub. Unsuspend it and try again.",
  insufficient_permissions:
    "Required read-only Contents and Metadata permissions were not granted on GitHub.",
  installation_callback_failed:
    "GitHub installation verification could not be completed. Please try again.",
  oauth_callback_failed:
    "GitHub OAuth PKCE verification failed. Please retry connecting GitHub.",
};

export function IntegrationsPage() {
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const {
    activeOrganization,
    isLoading: orgLoading,
    isError: orgIsError,
    error: orgError,
    refetch: refetchOrgs,
  } = useActiveOrganization();

  const activeOrgId = activeOrganization?.id ?? null;
  const integrationsQuery = useIntegrations(activeOrgId);
  const authorizeMutation = useAuthorizeGitHub(activeOrgId ?? "");

  const [callbackBanner, setCallbackBanner] = useState<CallbackBanner | null>(null);
  const [integrationToDisconnect, setIntegrationToDisconnect] =
    useState<Integration | null>(null);

  useEffect(() => {
    const ghStatus = searchParams.get("github");
    if (!ghStatus) return;

    if (ghStatus === "connected") {
      setCallbackBanner({
        tone: "success",
        message: "GitHub App installation connected and verified.",
      });
      if (activeOrgId) {
        queryClient.invalidateQueries({ queryKey: integrationKeys.all(activeOrgId) });
      }
    } else if (ghStatus === "pending_approval" || ghStatus === "pending") {
      setCallbackBanner({
        tone: "warning",
        message:
          "GitHub organization administrator approval is pending for this installation. Once approved on GitHub, click Connect GitHub again to finish linking.",
      });
    } else if (ghStatus === "cancelled") {
      setCallbackBanner({
        tone: "warning",
        message: "GitHub authorization was cancelled before completing installation linking.",
      });
    } else if (ghStatus === "error") {
      const reason = searchParams.get("reason") ?? searchParams.get("code") ?? "";
      setCallbackBanner({
        tone: "error",
        message:
          CALLBACK_ERROR_MESSAGES[reason] ??
          "GitHub App authorization did not complete. Please retry.",
      });
    }

    const cleaned = new URLSearchParams(searchParams);
    for (const key of [
      "github",
      "integration_id",
      "reason",
      "code",
      "state",
      "installation_id",
    ]) {
      cleaned.delete(key);
    }
    setSearchParams(cleaned, { replace: true });
  }, [activeOrgId, queryClient, searchParams, setSearchParams]);

  if (orgLoading) {
    return (
      <div className="space-y-6" aria-label="Loading workspace integrations">
        <Skeleton className="h-8 w-56" />
        <div className="grid gap-5 md:grid-cols-2">
          <Skeleton className="h-56 w-full rounded-lg" />
          <Skeleton className="h-56 w-full rounded-lg" />
        </div>
      </div>
    );
  }

  if (orgIsError) {
    return (
      <Card className="border-rose-500/30">
        <CardContent className="flex items-center justify-between gap-4 p-6">
          <div className="flex items-start gap-3">
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" aria-hidden="true" />
            <div>
              <p className="text-sm font-semibold text-[var(--text-primary)]">
                Unable to load organization workspace
              </p>
              <p className="mt-1 text-xs text-[var(--text-secondary)]">
                {orgError?.message ?? "Unexpected error loading organizations."}
              </p>
            </div>
          </div>
          <Button type="button" variant="outline" size="sm" onClick={() => refetchOrgs()}>
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Retry
          </Button>
        </CardContent>
      </Card>
    );
  }

  if (!activeOrganization) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Integrations"
          description="Connect read-only GitHub App installations scoped to your OpsPilot organization."
        />
        <NoOrganizationState />
      </div>
    );
  }

  const canManage =
    activeOrganization.role === "owner" || activeOrganization.role === "admin";
  const integrations = integrationsQuery.data ?? [];

  async function handleConnectGitHub() {
    if (!canManage || !activeOrgId) return;
    setCallbackBanner(null);
    try {
      const response = await authorizeMutation.mutateAsync();
      window.location.assign(response.authorize_url);
    } catch {
      // Displayed via authorizeMutation.error
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Integrations"
        description={`Connect and verify read-only GitHub App installations for ${activeOrganization.name}. Multiple personal or GitHub organization installations can be linked per workspace.`}
        badge={
          <Badge variant="info" className="font-mono">
            {activeOrganization.slug}
          </Badge>
        }
        actions={
          canManage ? (
            <Button
              type="button"
              size="sm"
              disabled={authorizeMutation.isPending}
              onClick={handleConnectGitHub}
            >
              <Plus className="h-4 w-4" aria-hidden="true" />
              {authorizeMutation.isPending
                ? "Preparing GitHub..."
                : integrations.length > 0
                  ? "Add GitHub Installation"
                  : "Connect GitHub"}
            </Button>
          ) : (
            <Badge variant="secondary">Read-only ({activeOrganization.role})</Badge>
          )
        }
      />

      {callbackBanner && (
        <div
          role={callbackBanner.tone === "error" ? "alert" : "status"}
          className={
            callbackBanner.tone === "success"
              ? "flex items-start justify-between gap-3 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-200"
              : callbackBanner.tone === "warning"
                ? "flex items-start justify-between gap-3 rounded-md border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-xs text-amber-200"
                : "flex items-start justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
          }
        >
          <div className="flex items-start gap-2.5">
            {callbackBanner.tone === "success" ? (
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" aria-hidden="true" />
            ) : callbackBanner.tone === "warning" ? (
              <Clock className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
            ) : (
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
            )}
            <span>{callbackBanner.message}</span>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-6 px-2 text-xs"
            onClick={() => setCallbackBanner(null)}
          >
            Dismiss
          </Button>
        </div>
      )}

      {authorizeMutation.error && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
          <span>{formatGitHubIntegrationError(authorizeMutation.error)}</span>
        </div>
      )}

      {!canManage && (
        <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-3 text-xs text-[var(--text-secondary)]">
          Organization <strong className="text-[var(--text-primary)]">Owner</strong> or{" "}
          <strong className="text-[var(--text-primary)]">Admin</strong> permissions are required
          to connect, refresh, or disconnect GitHub App installations.
        </div>
      )}

      {/* Connected GitHub Installations */}
      <section aria-label="GitHub App installations" className="space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold text-[var(--text-primary)]">
            GitHub App Installations
          </h2>
          {integrationsQuery.isSuccess && (
            <Badge variant="secondary" className="font-mono">
              {integrations.length} connected
            </Badge>
          )}
        </div>

        {integrationsQuery.isLoading ? (
          <div
            aria-label="Loading GitHub integrations"
            className="grid gap-5 md:grid-cols-2"
          >
            <Skeleton className="h-56 w-full rounded-lg" />
            <Skeleton className="h-56 w-full rounded-lg" />
          </div>
        ) : integrationsQuery.isError ? (
          <div
            role="alert"
            className="flex items-center justify-between gap-4 rounded-lg border border-rose-500/30 bg-rose-500/10 p-5 text-xs text-rose-200"
          >
            <span>Failed to load integrations: {integrationsQuery.error.message}</span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => integrationsQuery.refetch()}
            >
              Retry
            </Button>
          </div>
        ) : integrations.length === 0 ? (
          <EmptyState
            icon={GitBranch}
            badge="Not Connected"
            title="No GitHub installations connected yet"
            description={
              canManage
                ? "Install OpsPilot's read-only GitHub App on your personal account or GitHub organization to discover and link repositories."
                : "Ask an organization Owner or Admin to install the read-only GitHub App for this workspace."
            }
            action={
              canManage ? (
                <Button
                  type="button"
                  size="sm"
                  disabled={authorizeMutation.isPending}
                  onClick={handleConnectGitHub}
                >
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  Connect GitHub
                </Button>
              ) : undefined
            }
          />
        ) : (
          <div className="grid gap-5 md:grid-cols-2">
            {integrations.map((integration) => (
              <GitHubIntegrationCard
                key={integration.id}
                orgId={activeOrganization.id}
                integration={integration}
                canManage={canManage}
                onRequestDisconnect={setIntegrationToDisconnect}
              />
            ))}
          </div>
        )}
      </section>

      {/* Local Data Infrastructure Card */}
      <Card>
        <CardHeader className="flex flex-row items-start justify-between gap-3">
          <div className="flex items-start gap-3">
            <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface-elevated)] p-2.5 text-[var(--text-secondary)]">
              <Database className="h-5 w-5" aria-hidden="true" />
            </div>
            <div>
              <CardTitle>Local Data Infrastructure</CardTitle>
              <CardDescription>
                Zero-cost local PostgreSQL (pgvector) and Redis containers via Docker Compose.
              </CardDescription>
            </div>
          </div>
          <Badge variant="info" className="font-mono">
            Local Docker
          </Badge>
        </CardHeader>
        <CardContent>
          <p className="text-xs text-[var(--text-secondary)]">
            GitHub App private keys stay strictly backend-only; short-lived installation tokens are
            encrypted with AES-256-GCM before Redis caching and never exposed to client JS.
          </p>
        </CardContent>
        <CardFooter className="gap-2">
          <Plug className="h-3.5 w-3.5 text-[var(--text-muted)]" aria-hidden="true" />
          <span>No paid cloud dependencies</span>
        </CardFooter>
      </Card>

      <DisconnectIntegrationDialog
        orgId={activeOrganization.id}
        integration={integrationToDisconnect}
        open={Boolean(integrationToDisconnect)}
        onOpenChange={(open) => {
          if (!open) setIntegrationToDisconnect(null);
        }}
      />
    </div>
  );
}
