import { AlertCircle, ShieldAlert, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { formatSyncErrorMessage } from "@/features/ingestion/formatters";
import { useDeleteDocument } from "@/hooks/useDocuments";
import { ApiClientError } from "@/types/api";
import type { ProjectDocument } from "@/types/document";

interface DeleteDocumentDialogProps {
  orgId: string;
  projectId: string;
  document: ProjectDocument | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDeleted?: (document: ProjectDocument) => void;
}

export function DeleteDocumentDialog({
  orgId,
  projectId,
  document,
  open,
  onOpenChange,
  onDeleted,
}: DeleteDocumentDialogProps) {
  const deleteMutation = useDeleteDocument(orgId, projectId);

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      deleteMutation.reset();
    }
    onOpenChange(nextOpen);
  }

  async function handleConfirm() {
    if (!document) return;
    try {
      await deleteMutation.mutateAsync(document.id);
      onOpenChange(false);
      onDeleted?.(document);
    } catch {
      // Displayed cleanly inside the dialog alert
    }
  }

  const isPinnedConflict =
    deleteMutation.error instanceof ApiClientError && deleteMutation.error.status === 409;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Delete uploaded document?</DialogTitle>
          <DialogDescription>
            This permanently deletes{" "}
            <span className="font-medium text-[var(--text-primary)]">
              {document?.title ?? "this document"}
            </span>{" "}
            (<code className="font-mono">{document?.filename}</code>), its extracted versions, and
            the stored original upload binary.
          </DialogDescription>
        </DialogHeader>

        {deleteMutation.error && (
          <div
            role="alert"
            className={`mt-3 flex items-start gap-2 rounded-md border px-3 py-2.5 text-xs ${
              isPinnedConflict
                ? "border-amber-500/30 bg-amber-500/10 text-amber-200"
                : "border-rose-500/30 bg-rose-500/10 text-rose-200"
            }`}
          >
            {isPinnedConflict ? (
              <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
            ) : (
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
            )}
            <span>
              {isPinnedConflict
                ? deleteMutation.error.message ||
                  "Document has pinned historical versions referenced by evidence and cannot be deleted."
                : formatSyncErrorMessage(
                    deleteMutation.error,
                    "Unable to delete document. Please try again.",
                  )}
            </span>
          </div>
        )}

        <DialogFooter>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={deleteMutation.isPending}
            onClick={() => handleOpenChange(false)}
          >
            Cancel
          </Button>
          <Button
            type="button"
            variant="destructive"
            size="sm"
            disabled={deleteMutation.isPending || !document}
            onClick={handleConfirm}
          >
            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
            {deleteMutation.isPending ? "Deleting..." : "Delete Document"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
