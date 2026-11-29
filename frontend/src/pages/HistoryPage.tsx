import { History } from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

export function HistoryPage() {
  return (
    <div className="space-y-6">
      <PageHeader
        title="Investigation History"
        description="Inspect past investigations, individual agent steps, retrieved evidence, and replay runs."
        badge={<Badge variant="secondary">Audit & Replay</Badge>}
      />

      <EmptyState
        icon={History}
        title="No archived investigations yet"
        description="Completed and failed investigations will be persisted here with full execution steps, tool calls, and evaluation telemetry for later inspection and replay."
      />

      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>Run Archive</CardTitle>
            <CardDescription>Filterable archive of organization investigations.</CardDescription>
          </div>
          <div className="w-full sm:w-64">
            <Input disabled aria-label="Filter investigation history" placeholder="Filter runs..." />
          </div>
        </CardHeader>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Query</TableHead>
                <TableHead>Project</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Created</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow>
                <TableCell colSpan={4} className="py-8 text-center text-xs text-[var(--text-muted)]">
                  No historical runs recorded yet.
                </TableCell>
              </TableRow>
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  );
}
