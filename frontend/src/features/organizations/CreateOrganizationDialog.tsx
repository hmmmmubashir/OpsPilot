import { useState, type FormEvent } from "react";
import { AlertCircle } from "lucide-react";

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
import { useCreateOrganization } from "@/hooks/useOrganizations";

interface CreateOrganizationDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function CreateOrganizationDialog({
  open,
  onOpenChange,
}: CreateOrganizationDialogProps) {
  const createMutation = useCreateOrganization();
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);

  function resetForm() {
    setName("");
    setSlug("");
    setValidationError(null);
    createMutation.reset();
  }

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      resetForm();
    }
    onOpenChange(nextOpen);
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setValidationError(null);

    const trimmedName = name.trim();
    const trimmedSlug = slug.trim().toLowerCase();

    if (trimmedName.length < 2) {
      setValidationError("Organization name must be at least 2 characters.");
      return;
    }

    try {
      await createMutation.mutateAsync({
        name: trimmedName,
        slug: trimmedSlug || undefined,
      });
      handleOpenChange(false);
    } catch {
      // Surfaced via createMutation.error
    }
  }

  const activeError = validationError ?? createMutation.error?.message ?? null;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create organization</DialogTitle>
          <DialogDescription>
            Organizations isolate members, repositories, and investigation projects. You will be
            assigned as the initial owner.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="mt-4 space-y-4" noValidate>
          {activeError && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
              <span>{activeError}</span>
            </div>
          )}

          <div className="space-y-1.5">
            <label htmlFor="create-org-name" className="text-xs font-medium text-[var(--text-secondary)]">
              Organization name
            </label>
            <Input
              id="create-org-name"
              placeholder="Acme Platform"
              value={name}
              onChange={(event) => setName(event.target.value)}
              required
            />
          </div>

          <div className="space-y-1.5">
            <label htmlFor="create-org-slug" className="text-xs font-medium text-[var(--text-secondary)]">
              Slug <span className="text-[var(--text-muted)]">(optional)</span>
            </label>
            <Input
              id="create-org-slug"
              placeholder="acme-platform"
              value={slug}
              onChange={(event) => setSlug(event.target.value)}
              className="font-mono text-xs"
            />
            <p className="text-[11px] text-[var(--text-muted)]">
              Lowercase letters, numbers, and single hyphens. Auto-generated if omitted.
            </p>
          </div>

          <DialogFooter>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => handleOpenChange(false)}
            >
              Cancel
            </Button>
            <Button type="submit" size="sm" disabled={createMutation.isPending}>
              {createMutation.isPending ? "Creating..." : "Create organization"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
