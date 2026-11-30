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
import { useCreateProject } from "@/hooks/useProjects";

interface CreateProjectDialogProps {
  orgId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function CreateProjectDialog({
  orgId,
  open,
  onOpenChange,
}: CreateProjectDialogProps) {
  const createMutation = useCreateProject(orgId);
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [description, setDescription] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      setName("");
      setSlug("");
      setDescription("");
      setValidationError(null);
      createMutation.reset();
    }
    onOpenChange(nextOpen);
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setValidationError(null);

    const trimmedName = name.trim();
    const trimmedSlug = slug.trim().toLowerCase();
    const trimmedDesc = description.trim();

    if (trimmedName.length < 2) {
      setValidationError("Project name must be at least 2 characters.");
      return;
    }

    try {
      await createMutation.mutateAsync({
        name: trimmedName,
        slug: trimmedSlug || undefined,
        description: trimmedDesc || undefined,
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
          <DialogTitle>Create project</DialogTitle>
          <DialogDescription>
            Projects scope repositories, uploaded documentation, and AI investigations within this
            organization.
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
            <label htmlFor="project-name" className="text-xs font-medium text-[var(--text-secondary)]">
              Project name
            </label>
            <Input
              id="project-name"
              placeholder="Core Billing API"
              value={name}
              onChange={(event) => setName(event.target.value)}
              required
            />
          </div>

          <div className="space-y-1.5">
            <label htmlFor="project-slug" className="text-xs font-medium text-[var(--text-secondary)]">
              Slug <span className="text-[var(--text-muted)]">(optional)</span>
            </label>
            <Input
              id="project-slug"
              placeholder="core-billing-api"
              value={slug}
              onChange={(event) => setSlug(event.target.value)}
              className="font-mono text-xs"
            />
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="project-description"
              className="text-xs font-medium text-[var(--text-secondary)]"
            >
              Description <span className="text-[var(--text-muted)]">(optional)</span>
            </label>
            <textarea
              id="project-description"
              rows={3}
              placeholder="Describe the codebase or service scope..."
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              className="w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
            />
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
              {createMutation.isPending ? "Creating..." : "Create project"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
