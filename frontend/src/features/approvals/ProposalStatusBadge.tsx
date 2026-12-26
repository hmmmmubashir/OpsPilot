import { Badge } from "@/components/ui/badge";
import type {
  ExecutionStatusBadgeValue,
  ProposalActionType,
  ProposalStatus,
} from "@/types/approval";

const STATUS_META: Record<
  ProposalStatus,
  { label: string; variant: "default" | "secondary" | "success" | "warning" | "danger" | "info" }
> = {
  DRAFT: { label: "Draft", variant: "secondary" },
  PENDING_APPROVAL: { label: "Pending Approval", variant: "warning" },
  APPROVED: { label: "Approved", variant: "success" },
  REJECTED: { label: "Rejected", variant: "danger" },
  EXPIRED: { label: "Expired", variant: "danger" },
  CANCELLED: { label: "Cancelled", variant: "secondary" },
  STALE: { label: "Stale", variant: "warning" },
};

const EXECUTION_STATUS_META: Record<
  ExecutionStatusBadgeValue,
  { label: string; variant: "default" | "secondary" | "success" | "warning" | "danger" | "info" }
> = {
  NOT_EXECUTED: { label: "Not Executed", variant: "secondary" },
  QUEUED: { label: "Execution Queued", variant: "info" },
  RUNNING: { label: "Executing", variant: "info" },
  SUCCEEDED: { label: "PR Created", variant: "success" },
  FAILED: { label: "Execution Failed", variant: "danger" },
  NEEDS_RECONCILIATION: { label: "Needs Reconciliation", variant: "warning" },
  CANCELLED: { label: "Execution Cancelled", variant: "secondary" },
};

const ACTION_LABELS: Record<ProposalActionType, string> = {
  CREATE_FILE: "Create File",
  MODIFY_FILE: "Modify File",
  DELETE_FILE: "Delete File",
  CREATE_PULL_REQUEST: "Create Pull Request",
};

export function ProposalStatusBadge({ status }: { status: ProposalStatus }) {
  const meta = STATUS_META[status] ?? { label: status, variant: "default" as const };
  return <Badge variant={meta.variant}>{meta.label}</Badge>;
}

export function ProposalActionBadge({ actionType }: { actionType: ProposalActionType }) {
  return (
    <Badge variant="info" className="font-mono">
      {ACTION_LABELS[actionType] ?? actionType}
    </Badge>
  );
}

export function ExecutionStatusBadge({ status }: { status: ExecutionStatusBadgeValue }) {
  const meta = EXECUTION_STATUS_META[status] ?? { label: status, variant: "default" as const };
  return <Badge variant={meta.variant}>{meta.label}</Badge>;
}
