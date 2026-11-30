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
import { useAddMember } from "@/hooks/useOrganizations";
import type { MembershipRole } from "@/types/organization";

interface AddMemberDialogProps {
  orgId: string;
  actorRole: MembershipRole;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function AddMemberDialog({
  orgId,
  actorRole,
  open,
  onOpenChange,
}: AddMemberDialogProps) {
  const addMemberMutation = useAddMember(orgId);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<MembershipRole>("member");
  const [validationError, setValidationError] = useState<string | null>(null);

  const allowedRoles: MembershipRole[] =
    actorRole === "owner"
      ? ["viewer", "member", "admin", "owner"]
      : ["viewer", "member"];

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      setEmail("");
      setRole("member");
      setValidationError(null);
      addMemberMutation.reset();
    }
    onOpenChange(nextOpen);
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setValidationError(null);

    const normalizedEmail = email.trim().toLowerCase();
    if (!normalizedEmail || !normalizedEmail.includes("@")) {
      setValidationError("Enter a valid registered user email address.");
      return;
    }

    try {
      await addMemberMutation.mutateAsync({
        email: normalizedEmail,
        role,
      });
      handleOpenChange(false);
    } catch {
      // Surfaced via addMemberMutation.error
    }
  }

  const errorMessage = validationError ?? addMemberMutation.error?.message ?? null;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add organization member</DialogTitle>
          <DialogDescription>
            Add an existing registered OpsPilot user by email and assign their role.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="mt-4 space-y-4">
          {errorMessage && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
              <span>{errorMessage}</span>
            </div>
          )}

          <div className="space-y-1.5">
            <label
              htmlFor="add-member-email"
              className="block text-xs font-medium text-[var(--text-secondary)]"
            >
              User email
            </label>
            <Input
              id="add-member-email"
              type="email"
              placeholder="teammate@company.com"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              disabled={addMemberMutation.isPending}
              required
              autoFocus
            />
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="add-member-role"
              className="block text-xs font-medium text-[var(--text-secondary)]"
            >
              Role
            </label>
            <select
              id="add-member-role"
              value={role}
              onChange={(event) => setRole(event.target.value as MembershipRole)}
              disabled={addMemberMutation.isPending}
              className="flex h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-sm text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
            >
              {allowedRoles.map((option) => (
                <option key={option} value={option} className="capitalize">
                  {option.charAt(0).toUpperCase() + option.slice(1)}
                </option>
              ))}
            </select>
            {actorRole === "admin" && (
              <p className="text-[11px] text-[var(--text-muted)]">
                Admins can assign Member or Viewer roles. Only Owners can grant Admin or Owner privileges.
              </p>
            )}
          </div>

          <DialogFooter>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => handleOpenChange(false)}
              disabled={addMemberMutation.isPending}
            >
              Cancel
            </Button>
            <Button type="submit" size="sm" disabled={addMemberMutation.isPending}>
              {addMemberMutation.isPending ? "Adding..." : "Add member"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
