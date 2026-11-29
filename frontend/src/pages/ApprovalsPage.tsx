import { CheckSquare, ShieldAlert } from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";

export function ApprovalsPage() {
  return (
    <div className="space-y-6">
      <PageHeader
        title="Approvals"
        description="Review and explicitly authorize proposed external write actions before execution."
        badge={<Badge variant="warning">Human Gate Required</Badge>}
      />

      <Card>
        <CardHeader className="flex flex-row items-start gap-3 space-y-0">
          <div className="mt-0.5 rounded-md border border-amber-500/25 bg-amber-500/10 p-2 text-amber-300">
            <ShieldAlert className="h-4 w-4" aria-hidden="true" />
          </div>
          <div className="space-y-1">
            <CardTitle>Mandatory Human-in-the-Loop Policy</CardTitle>
            <CardDescription>
              Autonomous agents may read indexed repositories, search documentation, and verify
              hypotheses. Creating GitHub issues, opening pull requests, or posting comments
              always requires explicit approval here.
            </CardDescription>
          </div>
        </CardHeader>
      </Card>

      <EmptyState
        icon={CheckSquare}
        title="No pending approval requests"
        description="When an investigation proposes an external write action, the target repository, payload preview, and supporting evidence will appear in this queue for sign-off."
      />
    </div>
  );
}
