import { Database, GitBranch, Plug } from "lucide-react";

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
import { StatusIndicator } from "@/components/ui/status-indicator";

export function IntegrationsPage() {
  return (
    <div className="space-y-6">
      <PageHeader
        title="Integrations"
        description="External and local integrations supported by OpsPilot. Integration status is reported truthfully without fabricated connections."
      />

      <div className="grid gap-5 md:grid-cols-2">
        <Card>
          <CardHeader className="flex flex-row items-start justify-between gap-3">
            <div className="flex items-start gap-3">
              <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface-elevated)] p-2.5 text-[var(--text-secondary)]">
                <GitBranch className="h-5 w-5" aria-hidden="true" />
              </div>
              <div>
                <CardTitle>GitHub</CardTitle>
                <CardDescription>
                  Read-only repository indexing and approval-gated issue or pull request actions.
                </CardDescription>
              </div>
            </div>
            <Badge variant="secondary">MVP Target</Badge>
          </CardHeader>
          <CardContent>
            <StatusIndicator tone="neutral" label="Not Connected" />
          </CardContent>
          <CardFooter className="justify-between">
            <span>Integration adapter planned in a later task</span>
            <Button type="button" variant="secondary" size="sm" disabled>
              Configure
            </Button>
          </CardFooter>
        </Card>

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
              Configured locally for database storage and future caching/queueing. Managed through
              backend configuration rather than external SaaS tokens.
            </p>
          </CardContent>
          <CardFooter className="gap-2">
            <Plug className="h-3.5 w-3.5 text-[var(--text-muted)]" aria-hidden="true" />
            <span>No paid cloud dependencies</span>
          </CardFooter>
        </Card>
      </div>
    </div>
  );
}
