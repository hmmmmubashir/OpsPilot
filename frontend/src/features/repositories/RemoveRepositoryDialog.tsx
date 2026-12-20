import { AlertCircle, Unlink } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useRemoveRepository } from "@/hooks/useRepositories";
import type { Repository } from "@/types/repository";

interface RemoveRepositoryDialogProps {
  orgId: string;
  projectId: string;
  repository: Repository | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function RemoveRepositoryDialog({
  orgId,
  projectId,
  repository,
  open,
  onOpenChange,
}: RemoveRepositoryDialogProps) {
  const removeMutation = useRemoveRepository(orgId, projectId);

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      removeMutation.reset();
    }
    onOpenChange(nextOpen);
  }

  async function handleConfirm() {
    if (!repository) return;
    try {
      await removeMutation.mutateAsync(repository.id);
      handleOpenChange(false);
    } catch {
      // Displayed via removeMutation.error
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Disconnect repository from project</DialogTitle>
          <DialogDescription>
            Unlinking{" "}
            <code className="font-mono text-[var(--text-primary)]">{repository?.full_name}</code>{" "}
            removes the repository association from this project. Under OpsPilot&apos;s ADR-0007
            repository retention policy, future indexed source files, chunks, and vector embeddings
            will be removed upon unlinking.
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
            disabled={removeMutation.isPending || !repository}
          >
            <Unlink className="h-3.5 w-3.5" aria-hidden="true" />
            {removeMutation.isPending ? "Unlinking..." : "Disconnect repository"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
