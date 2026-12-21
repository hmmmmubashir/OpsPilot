import { RefreshCw, ShieldAlert } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { Repository } from "@/types/repository";

interface ForceSyncDialogProps {
  repository: Repository | null;
  open: boolean;
  isSubmitting: boolean;
  onOpenChange: (open: boolean) => void;
  onConfirm: (repoId: string) => Promise<void> | void;
}

export function ForceSyncDialog({
  repository,
  open,
  isSubmitting,
  onOpenChange,
  onConfirm,
}: ForceSyncDialogProps) {
  if (!repository) {
    return null;
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Force repository synchronization?</DialogTitle>
          <DialogDescription>
            This bypasses the unchanged commit shortcut for{" "}
            <span className="font-mono font-medium text-[var(--text-primary)]">
              {repository.full_name}
            </span>{" "}
            and re-evaluates the full repository tree from GitHub.
          </DialogDescription>
        </DialogHeader>

        <div className="mt-3 flex items-start gap-2.5 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2.5 text-xs text-amber-200">
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
          <p className="leading-relaxed">
            Force synchronization issues additional GitHub API calls and re-parses eligible source
            files even if the HEAD commit SHA has not changed. Existing ingestion limits and security
            exclusions still apply.
          </p>
        </div>

        <DialogFooter>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => onOpenChange(false)}
            disabled={isSubmitting}
          >
            Cancel
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={isSubmitting}
            onClick={() => onConfirm(repository.id)}
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${isSubmitting ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            {isSubmitting ? "Queueing..." : "Confirm Force Sync"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
