import { AlertCircle, UserMinus } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useRemoveMember } from "@/hooks/useOrganizations";
import type { OrganizationMember } from "@/types/organization";

interface RemoveMemberDialogProps {
  orgId: string;
  orgName: string;
  member: OrganizationMember | null;
  isSelf: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function RemoveMemberDialog({
  orgId,
  orgName,
  member,
  isSelf,
  open,
  onOpenChange,
}: RemoveMemberDialogProps) {
  const removeMutation = useRemoveMember(orgId);

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      removeMutation.reset();
    }
    onOpenChange(nextOpen);
  }

  async function handleConfirm() {
    if (!member) return;
    try {
      await removeMutation.mutateAsync({
        userId: member.user_id,
        isSelf,
      });
      handleOpenChange(false);
    } catch {
      // Surfaced via removeMutation.error (including 409 sole-owner conflict)
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{isSelf ? "Leave organization" : "Remove member"}</DialogTitle>
          <DialogDescription>
            {isSelf ? (
              <>
                You will immediately lose access to{" "}
                <span className="font-medium text-[var(--text-primary)]">{orgName}</span> and its
                projects unless re-added by an owner or admin.
              </>
            ) : (
              <>
                Remove{" "}
                <span className="font-medium text-[var(--text-primary)]">
                  {member?.full_name}
                </span>{" "}
                (<code className="font-mono">{member?.email}</code>) from{" "}
                <span className="font-medium text-[var(--text-primary)]">{orgName}</span>?
              </>
            )}
          </DialogDescription>
        </DialogHeader>

        {removeMutation.error && (
          <div
            role="alert"
            className="mt-3 flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
            <span>{removeMutation.error.message}</span>
          </div>
        )}

        <DialogFooter>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => handleOpenChange(false)}
            disabled={removeMutation.isPending}
          >
            Cancel
          </Button>
          <Button
            type="button"
            variant="destructive"
            size="sm"
            onClick={handleConfirm}
            disabled={removeMutation.isPending || !member}
          >
            <UserMinus className="h-3.5 w-3.5" aria-hidden="true" />
            {removeMutation.isPending
              ? isSelf
                ? "Leaving..."
                : "Removing..."
              : isSelf
                ? "Leave organization"
                : "Remove member"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
