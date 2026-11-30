import { useState } from "react";
import { Building2, Plus } from "lucide-react";

import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { CreateOrganizationDialog } from "@/features/organizations/CreateOrganizationDialog";

export function NoOrganizationState() {
  const [createOpen, setCreateOpen] = useState(false);

  return (
    <>
      <EmptyState
        icon={Building2}
        badge="Onboarding"
        title="No organization workspace selected"
        description="You do not currently belong to any organization. Create a new organization workspace to manage projects, repositories, and investigations."
        action={
          <Button type="button" size="sm" onClick={() => setCreateOpen(true)}>
            <Plus className="h-4 w-4" aria-hidden="true" />
            Create your first organization
          </Button>
        }
      />
      <CreateOrganizationDialog open={createOpen} onOpenChange={setCreateOpen} />
    </>
  );
}
