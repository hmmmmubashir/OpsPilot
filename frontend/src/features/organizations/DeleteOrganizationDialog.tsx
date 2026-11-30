import { useState, type FormEvent } from "react";
import { AlertCircle, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useDeleteOrganization } from "@/hooks/useOrganizations";

interface DeleteOrganizationDialogProps {
  orgId: string;
  orgName: string;
  orgSlug: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDeleted?: () => void;
}

export function DeleteOrganizationDialog({
  orgId,
  orgName,
  orgSlug,
  open,
  onOpenChange,
  onDeleted,
}: DeleteOrganizationDialogProps) {
  const deleteMutation = useDeleteOrganization();
  const [confirmSlug, setConfirmSlug] = useState("");

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      setConfirmSlug("");
      deleteMutation.reset();
    }
    onOpenChange(nextOpen);
  }

  const slugMatches = confirmSlug.trim() === orgSlug;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!slugMatches) return;

    try {
      await deleteMutation.mutateAsync({
        orgId,
        payload: { confirm_slug: confirmSlug.trim() },
      });
      handleOpenChange(false);
      onDeleted?.();
    } catch {
      // Surfaced via deleteMutation.error
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Delete organization</DialogTitle>
          <DialogDescription>
            This permanently deletes{" "}
            <span className="font-medium text-[var(--text-primary)]">{orgName}</span>, all of its
            memberships, and all projects inside it. Individual user accounts are preserved.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="mt-4 space-y-4">
          {deleteMutation.error && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
              <span>{deleteMutation.error.message}</span>
            </div>
          )}

          <div className="space-y-1.5">
            <label
              htmlFor="confirm-org-slug"
              className="block text-xs font-medium text-[var(--text-secondary)]"
            >
              Type <code className="font-mono text-rose-300">{orgSlug}</code> to confirm deletion
            </label>
            <Input
              id="confirm-org-slug"
              value={confirmSlug}
              onChange={(event) => setConfirmSlug(event.target.value)}
              placeholder={orgSlug}
              disabled={deleteMutation.isPending}
              autoComplete="off"
              autoFocus
            />
          </div>

          <DialogFooter>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => handleOpenChange(false)}
              disabled={deleteMutation.isPending}
            >
              Cancel
            </Button>
            <Button
              type="submit"
              variant="destructive"
              size="sm"
              disabled={!slugMatches || deleteMutation.isPending}
            >
              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
              {deleteMutation.isPending ? "Deleting..." : "Delete organization"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
