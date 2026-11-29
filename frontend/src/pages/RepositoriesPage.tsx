import { FolderGit2 } from "lucide-react";

import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

export function RepositoriesPage() {
  return (
    <div className="space-y-6">
      <PageHeader
        title="Repositories"
        description="Manage connected GitHub repositories and inspect indexing progress for code retrieval."
        badge={<Badge variant="secondary">GitHub Scope</Badge>}
        actions={
          <Button type="button" variant="secondary" size="sm" disabled>
            Connect Repository (Pending)
          </Button>
        }
      />

      <EmptyState
        icon={FolderGit2}
        badge="Not Connected"
        title="No repositories have been connected yet"
        description="GitHub repository integration and local indexing workers are not enabled in Task 03. Once connected, OpsPilot will index source files and commit metadata per project."
      />

      <Card>
        <CardHeader>
          <CardTitle>Indexed Repositories</CardTitle>
          <CardDescription>
            Repository connections are scoped to a parent organization and project.
          </CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Repository</TableHead>
                <TableHead>Default Branch</TableHead>
                <TableHead>Index Status</TableHead>
                <TableHead>Last Synced</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow>
                <TableCell colSpan={4} className="py-8 text-center text-xs text-[var(--text-muted)]">
                  No repository records exist yet.
                </TableCell>
              </TableRow>
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  );
}
