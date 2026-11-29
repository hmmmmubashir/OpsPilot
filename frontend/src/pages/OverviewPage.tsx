import {
  Activity,
  CheckCircle2,
  FolderGit2,
  FolderKanban,
  RefreshCw,
  SearchCode,
  ShieldCheck,
} from "lucide-react";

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
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusIndicator } from "@/components/ui/status-indicator";
import { useHealthStatus } from "@/hooks/useHealthStatus";
import { env } from "@/lib/env";

const METRIC_SLOTS = [
  {
    label: "Connected Repositories",
    icon: FolderGit2,
    note: "Awaiting GitHub integration",
  },
  {
    label: "Total Investigations",
    icon: SearchCode,
    note: "Awaiting investigation engine",
  },
  {
    label: "Verification Coverage",
    icon: CheckCircle2,
    note: "Available once investigations run",
  },
  {
    label: "Pending Approvals",
    icon: ShieldCheck,
    note: "No queued external writes",
  },
] as const;

export function OverviewPage() {
  const healthQuery = useHealthStatus();

  return (
    <div className="space-y-6">
      <PageHeader
        title="Overview Dashboard"
        description="Operational readiness and workspace overview. Real project, repository, and investigation metrics will appear here as backend capabilities come online."
        badge={
          <Badge variant="info" className="font-mono">
            Foundation Shell
          </Badge>
        }
        actions={
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => healthQuery.refetch()}
            disabled={healthQuery.isFetching}
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${healthQuery.isFetching ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            Check API
          </Button>
        }
      />

      {/* Live Backend API Health */}
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 pb-3">
          <div className="space-y-1">
            <CardTitle>Backend Service Connectivity</CardTitle>
            <CardDescription>
              Live status fetched from{" "}
              <code className="rounded bg-[var(--bg-canvas)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-primary)]">
                {env.apiBaseUrl}/api/v1/health
              </code>
            </CardDescription>
          </div>
          {healthQuery.isLoading ? (
            <StatusIndicator tone="active" label="Connecting" pulse />
          ) : healthQuery.isError ? (
            <StatusIndicator tone="error" label="Unreachable" />
          ) : (
            <StatusIndicator tone="healthy" label="Operational" />
          )}
        </CardHeader>

        <CardContent>
          {healthQuery.isLoading && (
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
          )}

          {healthQuery.isError && (
            <div
              role="status"
              className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-rose-500/25 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
            >
              <span>Backend unreachable: {healthQuery.error.message}</span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => healthQuery.refetch()}
              >
                Retry
              </Button>
            </div>
          )}

          {healthQuery.isSuccess && (
            <dl className="grid grid-cols-2 gap-4 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-4 sm:grid-cols-4">
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">Status</dt>
                <dd className="mt-1 font-mono text-sm font-medium text-emerald-300">
                  {healthQuery.data.status}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">Service</dt>
                <dd className="mt-1 text-sm font-medium text-[var(--text-primary)]">
                  {healthQuery.data.service}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">Version</dt>
                <dd className="mt-1 font-mono text-sm text-[var(--text-primary)]">
                  {healthQuery.data.version}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-[var(--text-muted)]">Environment</dt>
                <dd className="mt-1 font-mono text-sm text-[var(--text-primary)]">
                  {healthQuery.data.environment}
                </dd>
              </div>
            </dl>
          )}
        </CardContent>
      </Card>

      {/* Structural Telemetry Slots (Zero Fabricated Metrics) */}
      <section aria-label="Workspace telemetry slots" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {METRIC_SLOTS.map((slot) => {
          const Icon = slot.icon;
          return (
            <Card key={slot.label}>
              <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                <CardTitle className="text-xs font-medium text-[var(--text-secondary)]">
                  {slot.label}
                </CardTitle>
                <Icon className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
              </CardHeader>
              <CardContent>
                <p className="font-mono text-2xl font-semibold text-[var(--text-muted)]">—</p>
                <p className="mt-1 text-[11px] text-[var(--text-muted)]">{slot.note}</p>
              </CardContent>
            </Card>
          );
        })}
      </section>

      {/* Recent Activity & Project Summaries */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Recent Activity</CardTitle>
            <CardDescription>
              Live investigation runs, repository sync events, and approval actions.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <EmptyState
              icon={Activity}
              title="No activity recorded yet"
              description="Investigation runs and repository indexing events will stream here once workspace workflows are enabled."
            />
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Project Summaries</CardTitle>
            <CardDescription>
              Organization-scoped projects and linked knowledge bases.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <EmptyState
              icon={FolderKanban}
              title="No projects available yet"
              description="The PostgreSQL projects schema is ready. Project creation and listing endpoints will be added in an upcoming task."
            />
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
