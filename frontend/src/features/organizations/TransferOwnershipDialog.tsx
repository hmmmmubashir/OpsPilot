import { useEffect, useState, type FormEvent } from "react";
import { AlertCircle, ArrowRightLeft } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useTransferOwnership } from "@/hooks/useOrganizations";
import type { OrganizationMember } from "@/types/organization";

interface TransferOwnershipDialogProps {
  orgId: string;
  orgName: string;
  candidates: OrganizationMember[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function TransferOwnershipDialog({
  orgId,
  orgName,
  candidates,
  open,
  onOpenChange,
}: TransferOwnershipDialogProps) {
  const transferMutation = useTransferOwnership(orgId);
  const [selectedUserId, setSelectedUserId] = useState<string>(candidates[0]?.user_id ?? "");
  const [demoteTo, setDemoteTo] = useState<"admin" | "member">("admin");

  useEffect(() => {
    if (open) {
      setSelectedUserId(candidates[0]?.user_id ?? "");
      setDemoteTo("admin");
      transferMutation.reset();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, candidates]);

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      transferMutation.reset();
    }
    onOpenChange(nextOpen);
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedUserId) return;

    try {
      await transferMutation.mutateAsync({
        target_user_id: selectedUserId,
        demote_current_owner_to: demoteTo,
      });
      handleOpenChange(false);
    } catch {
      // Surfaced via transferMutation.error
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Transfer organization ownership</DialogTitle>
          <DialogDescription>
            Promote another member to Owner of{" "}
            <span className="font-medium text-[var(--text-primary)]">{orgName}</span> and choose
            your resulting role.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="mt-4 space-y-4">
          {transferMutation.error && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
              <span>{transferMutation.error.message}</span>
            </div>
          )}

          <div className="space-y-1.5">
            <label
              htmlFor="transfer-owner-select"
              className="block text-xs font-medium text-[var(--text-secondary)]"
            >
              New owner
            </label>
            <select
              id="transfer-owner-select"
              value={selectedUserId}
              onChange={(event) => setSelectedUserId(event.target.value)}
              disabled={transferMutation.isPending || candidates.length === 0}
              className="flex h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-sm text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
            >
              {candidates.map((candidate) => (
                <option key={candidate.user_id} value={candidate.user_id}>
                  {candidate.full_name} ({candidate.email}) — {candidate.role}
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="transfer-demote-select"
              className="block text-xs font-medium text-[var(--text-secondary)]"
            >
              Your role after transfer
            </label>
            <select
              id="transfer-demote-select"
              value={demoteTo}
              onChange={(event) => setDemoteTo(event.target.value as "admin" | "member")}
              disabled={transferMutation.isPending}
              className="flex h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-sm text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
            >
              <option value="admin">Admin</option>
              <option value="member">Member</option>
            </select>
          </div>

          <DialogFooter>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => handleOpenChange(false)}
              disabled={transferMutation.isPending}
            >
              Cancel
            </Button>
            <Button
              type="submit"
              size="sm"
              disabled={transferMutation.isPending || !selectedUserId}
            >
              <ArrowRightLeft className="h-3.5 w-3.5" aria-hidden="true" />
              {transferMutation.isPending ? "Transferring..." : "Transfer ownership"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
