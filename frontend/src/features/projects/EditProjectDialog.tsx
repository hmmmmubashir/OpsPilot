import { useEffect, useState, type FormEvent } from "react";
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
import { useUpdateProject } from "@/hooks/useProjects";
import type { Project, ProjectStatus } from "@/types/project";

interface EditProjectDialogProps {
  orgId: string;
  project: Project;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function EditProjectDialog({
  orgId,
  project,
  open,
  onOpenChange,
}: EditProjectDialogProps) {
  const updateMutation = useUpdateProject(orgId, project.id);
  const [name, setName] = useState(project.name);
  const [slug, setSlug] = useState(project.slug);
  const [description, setDescription] = useState(project.description ?? "");
  const [status, setStatus] = useState<ProjectStatus>(project.status);
  const [validationError, setValidationError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setName(project.name);
      setSlug(project.slug);
      setDescription(project.description ?? "");
      setStatus(project.status);
      setValidationError(null);
      updateMutation.reset();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, project.id]);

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
    if (trimmedSlug.length < 2) {
      setValidationError("Project slug must be at least 2 characters.");
      return;
    }

    try {
      await updateMutation.mutateAsync({
        name: trimmedName,
        slug: trimmedSlug,
        description: trimmedDesc || null,
        status,
      });
      onOpenChange(false);
    } catch {
      // Surfaced via updateMutation.error
    }
  }

  const activeError = validationError ?? updateMutation.error?.message ?? null;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Edit project</DialogTitle>
          <DialogDescription>
            Update project name, slug, description, or lifecycle status.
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
            <label htmlFor="edit-project-name" className="text-xs font-medium text-[var(--text-secondary)]">
              Project name
            </label>
            <Input
              id="edit-project-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              required
            />
          </div>

          <div className="space-y-1.5">
            <label htmlFor="edit-project-slug" className="text-xs font-medium text-[var(--text-secondary)]">
              Slug
            </label>
            <Input
              id="edit-project-slug"
              value={slug}
              onChange={(event) => setSlug(event.target.value)}
              className="font-mono text-xs"
              required
            />
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="edit-project-description"
              className="text-xs font-medium text-[var(--text-secondary)]"
            >
              Description
            </label>
            <textarea
              id="edit-project-description"
              rows={3}
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              className="w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
            />
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="edit-project-status"
              className="text-xs font-medium text-[var(--text-secondary)]"
            >
              Status
            </label>
            <select
              id="edit-project-status"
              value={status}
              onChange={(event) => setStatus(event.target.value as ProjectStatus)}
              className="flex h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-sm text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
            >
              <option value="active">Active</option>
              <option value="archived">Archived</option>
            </select>
          </div>

          <DialogFooter>
            <Button type="button" variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" size="sm" disabled={updateMutation.isPending}>
              {updateMutation.isPending ? "Saving..." : "Save changes"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
