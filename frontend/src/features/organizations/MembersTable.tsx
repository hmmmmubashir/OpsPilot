import { useState } from "react";
import { AlertCircle, ArrowRightLeft, RefreshCw, UserMinus, UserPlus } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { AddMemberDialog } from "@/features/organizations/AddMemberDialog";
import { MemberRoleSelect } from "@/features/organizations/MemberRoleSelect";
import { RemoveMemberDialog } from "@/features/organizations/RemoveMemberDialog";
import { TransferOwnershipDialog } from "@/features/organizations/TransferOwnershipDialog";
import {
  useOrganizationMembers,
  useUpdateMemberRole,
} from "@/hooks/useOrganizations";
import type { MembershipRole, OrganizationMember } from "@/types/organization";

interface MembersTableProps {
  orgId: string;
  orgName: string;
  actorRole: MembershipRole;
  currentUserId: string;
}

export function MembersTable({
  orgId,
  orgName,
  actorRole,
  currentUserId,
}: MembersTableProps) {
  const membersQuery = useOrganizationMembers(orgId);
  const roleMutation = useUpdateMemberRole(orgId);

  const [addOpen, setAddOpen] = useState(false);
  const [transferOpen, setTransferOpen] = useState(false);
  const [memberToRemove, setMemberToRemove] = useState<OrganizationMember | null>(null);

  const members = membersQuery.data ?? [];
  const ownerCount = members.filter((m) => m.role === "owner").length;
  const isOnlyOwner = ownerCount <= 1;

  const canManageMembers = actorRole === "owner" || actorRole === "admin";
  const isOwnerActor = actorRole === "owner";
  const transferCandidates = members.filter((m) => m.user_id !== currentUserId);

  async function handleRoleChange(member: OrganizationMember, nextRole: MembershipRole) {
    if (nextRole === member.role) return;
    try {
      await roleMutation.mutateAsync({
        userId: member.user_id,
        payload: { role: nextRole },
      });
    } catch {
      // Displayed via roleMutation.error
    }
  }

  function canRemoveMember(target: OrganizationMember): boolean {
    const isSelf = target.user_id === currentUserId;
    if (isSelf) {
      return !(target.role === "owner" && isOnlyOwner);
    }
    if (actorRole === "owner") return true;
    if (actorRole === "admin") {
      return target.role === "member" || target.role === "viewer";
    }
    return false;
  }

  return (
    <>
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <div className="flex items-center gap-2">
              <CardTitle>Organization Members</CardTitle>
              {membersQuery.isSuccess && (
                <Badge variant="secondary" className="font-mono">
                  {members.length}
                </Badge>
              )}
            </div>
            <CardDescription className="mt-1">
              Manage workspace membership and RBAC roles. Only owners can assign admin or owner privileges.
            </CardDescription>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {isOwnerActor && transferCandidates.length > 0 && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setTransferOpen(true)}
              >
                <ArrowRightLeft className="h-3.5 w-3.5" aria-hidden="true" />
                Transfer Ownership
              </Button>
            )}
            {canManageMembers && (
              <Button type="button" size="sm" onClick={() => setAddOpen(true)}>
                <UserPlus className="h-3.5 w-3.5" aria-hidden="true" />
                Add Member
              </Button>
            )}
          </div>
        </CardHeader>

        <CardContent className="space-y-4">
          {roleMutation.error && (
            <div
              role="alert"
              className="flex items-start justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
            >
              <div className="flex items-start gap-2">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
                <span>{roleMutation.error.message}</span>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-6 px-2 text-xs"
                onClick={() => roleMutation.reset()}
              >
                Dismiss
              </Button>
            </div>
          )}

          {membersQuery.isLoading ? (
            <div className="space-y-2.5" aria-label="Loading organization members">
              <Skeleton className="h-12 w-full rounded-md" />
              <Skeleton className="h-12 w-full rounded-md" />
            </div>
          ) : membersQuery.isError ? (
            <div
              role="alert"
              className="flex items-center justify-between gap-3 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
            >
              <span>Failed to load members: {membersQuery.error.message}</span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => membersQuery.refetch()}
              >
                <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                Retry
              </Button>
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Member</TableHead>
                  <TableHead>Role</TableHead>
                  <TableHead>Joined</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {members.map((member) => {
                  const isSelf = member.user_id === currentUserId;
                  const removable = canRemoveMember(member);
                  const isSoleOwnerSelf =
                    isSelf && member.role === "owner" && isOnlyOwner;

                  return (
                    <TableRow key={member.id}>
                      <TableCell>
                        <div className="flex items-center gap-2">
                          <span className="font-medium text-[var(--text-primary)]">
                            {member.full_name}
                          </span>
                          {isSelf && <Badge variant="secondary">You</Badge>}
                        </div>
                        <p className="font-mono text-xs text-[var(--text-muted)]">
                          {member.email}
                        </p>
                      </TableCell>
                      <TableCell>
                        <MemberRoleSelect
                          actorRole={actorRole}
                          targetMember={member}
                          isOnlyOwner={isOnlyOwner}
                          disabled={roleMutation.isPending}
                          onChangeRole={(nextRole) => handleRoleChange(member, nextRole)}
                        />
                      </TableCell>
                      <TableCell className="text-xs text-[var(--text-muted)]">
                        {new Date(member.created_at).toLocaleDateString()}
                      </TableCell>
                      <TableCell className="text-right">
                        {removable ? (
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="text-rose-300 hover:bg-rose-500/10 hover:text-rose-200"
                            onClick={() => setMemberToRemove(member)}
                          >
                            <UserMinus className="h-3.5 w-3.5" aria-hidden="true" />
                            {isSelf ? "Leave" : "Remove"}
                          </Button>
                        ) : isSoleOwnerSelf ? (
                          <span
                            className="text-[11px] text-[var(--text-muted)]"
                            title="Sole owner must transfer ownership or delete the organization before leaving."
                          >
                            Sole owner
                          </span>
                        ) : (
                          <span className="text-[11px] text-[var(--text-muted)]">—</span>
                        )}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {canManageMembers && (
        <AddMemberDialog
          orgId={orgId}
          actorRole={actorRole}
          open={addOpen}
          onOpenChange={setAddOpen}
        />
      )}

      {isOwnerActor && (
        <TransferOwnershipDialog
          orgId={orgId}
          orgName={orgName}
          candidates={transferCandidates}
          open={transferOpen}
          onOpenChange={setTransferOpen}
        />
      )}

      <RemoveMemberDialog
        orgId={orgId}
        orgName={orgName}
        member={memberToRemove}
        isSelf={memberToRemove?.user_id === currentUserId}
        open={Boolean(memberToRemove)}
        onOpenChange={(open) => {
          if (!open) setMemberToRemove(null);
        }}
      />
    </>
  );
}
