import { AlertCircle, Unplug } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useDisconnectIntegration } from "@/hooks/useIntegrations";
import type { Integration } from "@/types/integration";

interface DisconnectIntegrationDialogProps {
  orgId: string;
  integration: Integration | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function DisconnectIntegrationDialog({
  orgId,
  integration,
  open,
  onOpenChange,
}: DisconnectIntegrationDialogProps) {
  const disconnectMutation = useDisconnectIntegration(orgId);

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      disconnectMutation.reset();
    }
    onOpenChange(nextOpen);
  }

  async function handleConfirm() {
    if (!integration) return;
    try {
      await disconnectMutation.mutateAsync(integration.id);
      handleOpenChange(false);
    } catch {
      // Displayed via disconnectMutation.error
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Disconnect GitHub installation</DialogTitle>
          <DialogDescription>
            Disconnecting{" "}
            <span className="font-medium text-[var(--text-primary)]">
              @{integration?.external_account_login}
            </span>{" "}
            (installation{" "}
            <code className="font-mono">#{integration?.installation_id}</code>) removes this GitHub
            App connection from the organization. Existing linked project repository metadata is
            retained, but browsing repositories requires reconnecting an integration.
          </DialogDescription>
        </DialogHeader>

        {disconnectMutation.error && (
          <div
            role="alert"
            className="mt-3 flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
            <span>{disconnectMutation.error.message}</span>
          </div>
        )}

        <DialogFooter>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => handleOpenChange(false)}
            disabled={disconnectMutation.isPending}
          >
            Cancel
          </Button>
          <Button
            type="button"
            variant="destructive"
            size="sm"
            onClick={handleConfirm}
            disabled={disconnectMutation.isPending || !integration}
          >
            <Unplug className="h-3.5 w-3.5" aria-hidden="true" />
            {disconnectMutation.isPending ? "Disconnecting..." : "Disconnect integration"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
