import { Badge } from "@/components/ui/badge";
import type { MembershipRole, OrganizationMember } from "@/types/organization";

interface MemberRoleSelectProps {
  actorRole: MembershipRole;
  targetMember: OrganizationMember;
  isOnlyOwner: boolean;
  disabled?: boolean;
  onChangeRole: (nextRole: MembershipRole) => void;
}

const ROLE_LABELS: Record<MembershipRole, string> = {
  owner: "Owner",
  admin: "Admin",
  member: "Member",
  viewer: "Viewer",
};

function getRoleBadgeVariant(role: MembershipRole): "info" | "default" | "secondary" {
  if (role === "owner") return "info";
  if (role === "admin") return "default";
  return "secondary";
}

export function MemberRoleSelect({
  actorRole,
  targetMember,
  isOnlyOwner,
  disabled = false,
  onChangeRole,
}: MemberRoleSelectProps) {
  const isOwnerActor = actorRole === "owner";
  const isAdminActor = actorRole === "admin";
  const targetIsPrivileged =
    targetMember.role === "owner" || targetMember.role === "admin";
  const isSoleOwner = targetMember.role === "owner" && isOnlyOwner;

  // Member and viewer are strictly read-only; admins cannot modify owners or other admins.
  const canModify =
    isOwnerActor || (isAdminActor && !targetIsPrivileged);

  if (!canModify) {
    return (
      <Badge variant={getRoleBadgeVariant(targetMember.role)}>
        {ROLE_LABELS[targetMember.role]}
      </Badge>
    );
  }

  const selectableRoles: MembershipRole[] = isOwnerActor
    ? ["owner", "admin", "member", "viewer"]
    : ["member", "viewer"];

  return (
    <select
      aria-label={`Role for ${targetMember.email}`}
      value={targetMember.role}
      disabled={disabled || isSoleOwner}
      title={
        isSoleOwner
          ? "At least one owner is required. Transfer ownership first."
          : undefined
      }
      onChange={(event) => onChangeRole(event.target.value as MembershipRole)}
      className="flex h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)] disabled:cursor-not-allowed disabled:opacity-50"
    >
      {selectableRoles.map((role) => (
        <option key={role} value={role}>
          {ROLE_LABELS[role]}
        </option>
      ))}
    </select>
  );
}
