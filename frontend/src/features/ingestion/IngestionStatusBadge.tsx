import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  Clock,
  Loader2,
  XCircle,
} from "lucide-react";

import { Badge, type BadgeProps } from "@/components/ui/badge";
import type { IngestionJobStatus } from "@/types/ingestion";

interface IngestionStatusBadgeProps {
  status: IngestionJobStatus;
}

const STATUS_META: Record<
  IngestionJobStatus,
  {
    variant: BadgeProps["variant"];
    label: string;
    icon: typeof Clock;
    spin?: boolean;
  }
> = {
  queued: {
    variant: "secondary",
    label: "Queued",
    icon: Clock,
  },
  running: {
    variant: "info",
    label: "Running",
    icon: Loader2,
    spin: true,
  },
  completed: {
    variant: "success",
    label: "Completed",
    icon: CheckCircle2,
  },
  partial: {
    variant: "warning",
    label: "Partial",
    icon: AlertTriangle,
  },
  failed: {
    variant: "danger",
    label: "Failed",
    icon: XCircle,
  },
  cancelled: {
    variant: "secondary",
    label: "Cancelled",
    icon: Ban,
  },
};

export function IngestionStatusBadge({ status }: IngestionStatusBadgeProps) {
  const meta = STATUS_META[status] ?? {
    variant: "secondary" as const,
    label: status,
    icon: Clock,
  };
  const Icon = meta.icon;

  return (
    <Badge variant={meta.variant}>
      <Icon
        className={`h-3 w-3 ${meta.spin ? "animate-spin" : ""}`}
        aria-hidden="true"
      />
      {meta.label}
    </Badge>
  );
}
