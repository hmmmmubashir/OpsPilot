import { FileSearch, SearchCode } from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";

export function InvestigationsPage() {
  return (
    <div className="space-y-6">
      <PageHeader
        title="Investigations"
        description="Start evidence-driven repository investigations backed by multi-agent reasoning and independent verification."
        badge={<Badge variant="secondary">Workspace</Badge>}
      />

      <Card>
        <CardHeader>
          <CardTitle>New Investigation</CardTitle>
          <CardDescription>
            Ask a codebase question or describe a bug to trace root causes with file and line
            citations.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3 sm:flex-row">
          <Input
            disabled
            aria-label="Investigation prompt"
            placeholder="Investigation prompt available once RAG and LangGraph agents are implemented..."
          />
          <Button type="button" disabled className="shrink-0">
            Start Investigation
          </Button>
        </CardContent>
      </Card>

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="lg:col-span-2">
          <EmptyState
            icon={SearchCode}
            badge="Awaiting Agent Engine"
            title="No active investigations"
            description="When an investigation runs, this workspace will stream LangGraph agent steps, verified findings, source code line references, and retrieved technical documentation."
          />
        </div>

        <Card>
          <CardHeader>
            <CardTitle>Evidence Inspector</CardTitle>
            <CardDescription>
              Every finding requires verified source code, commit, or documentation evidence.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <div className="flex flex-col items-center justify-center rounded-md border border-dashed border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 py-10 text-center">
              <FileSearch className="mb-2 h-5 w-5 text-[var(--text-muted)]" aria-hidden="true" />
              <p className="text-xs font-medium text-[var(--text-secondary)]">
                No evidence selected
              </p>
              <p className="mt-1 text-[11px] text-[var(--text-muted)]">
                Citations and source snippets will appear here.
              </p>
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
