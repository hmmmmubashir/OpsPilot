import { Badge, type BadgeProps } from "@/components/ui/badge";
import type { DocumentStatus } from "@/types/document";

interface DocumentStatusBadgeProps {
  status: DocumentStatus;
}

const STATUS_META: Record<
  DocumentStatus,
  { variant: BadgeProps["variant"]; label: string }
> = {
  pending: { variant: "secondary", label: "Pending" },
  processing: { variant: "info", label: "Processing" },
  extracted: { variant: "success", label: "Extracted" },
  indexed: { variant: "success", label: "Indexed" },
  failed: { variant: "danger", label: "Failed" },
  deleted: { variant: "secondary", label: "Deleted" },
};

export function DocumentStatusBadge({ status }: DocumentStatusBadgeProps) {
  const meta = STATUS_META[status] ?? { variant: "secondary", label: status };
  return <Badge variant={meta.variant}>{meta.label}</Badge>;
}
