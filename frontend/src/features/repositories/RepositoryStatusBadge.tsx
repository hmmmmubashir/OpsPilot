import { Badge, type BadgeProps } from "@/components/ui/badge";
import type { RepositoryIndexStatus } from "@/types/repository";

interface RepositoryStatusBadgeProps {
  status: RepositoryIndexStatus;
}

const STATUS_META: Record<
  RepositoryIndexStatus,
  { variant: BadgeProps["variant"]; label: string }
> = {
  pending: { variant: "secondary", label: "Pending Indexing" },
  indexing: { variant: "info", label: "Indexing" },
  ready: { variant: "success", label: "Indexed" },
  failed: { variant: "danger", label: "Failed" },
};

export function RepositoryStatusBadge({ status }: RepositoryStatusBadgeProps) {
  const meta = STATUS_META[status] ?? { variant: "secondary", label: status };
  return <Badge variant={meta.variant}>{meta.label}</Badge>;
}
