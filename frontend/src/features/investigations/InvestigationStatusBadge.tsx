import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  Clock,
  HelpCircle,
  Loader2,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from "lucide-react";

import { Badge, type BadgeProps } from "@/components/ui/badge";
import type { InvestigationStatus, SupportClassification } from "@/types/investigation";

const INV_STATUS_META: Record<
  InvestigationStatus,
  {
    variant: BadgeProps["variant"];
    label: string;
    icon: typeof Clock;
    spin?: boolean;
  }
> = {
  queued: { variant: "secondary", label: "Queued", icon: Clock },
  running: { variant: "info", label: "Running", icon: Loader2, spin: true },
  completed: { variant: "success", label: "Completed", icon: CheckCircle2 },
  partial: { variant: "warning", label: "Partial", icon: AlertTriangle },
  failed: { variant: "danger", label: "Failed", icon: XCircle },
  cancelled: { variant: "secondary", label: "Cancelled", icon: Ban },
};

export function InvestigationStatusBadge({ status }: { status: InvestigationStatus | string }) {
  const meta = INV_STATUS_META[status as InvestigationStatus] ?? {
    variant: "secondary" as const,
    label: status,
    icon: Clock,
  };
  const Icon = meta.icon;

  return (
    <Badge variant={meta.variant}>
      <Icon className={`h-3 w-3 ${meta.spin ? "animate-spin" : ""}`} aria-hidden="true" />
      {meta.label}
    </Badge>
  );
}

const SUPPORT_META: Record<
  SupportClassification,
  {
    variant: BadgeProps["variant"];
    label: string;
    icon: typeof ShieldCheck;
  }
> = {
  supported: {
    variant: "success",
    label: "SUPPORTED",
    icon: ShieldCheck,
  },
  partially_supported: {
    variant: "warning",
    label: "PARTIALLY SUPPORTED",
    icon: AlertTriangle,
  },
  unsupported: {
    variant: "secondary",
    label: "UNSUPPORTED",
    icon: HelpCircle,
  },
  contradicted: {
    variant: "danger",
    label: "CONTRADICTED",
    icon: ShieldAlert,
  },
};

export function SupportStatusBadge({ status }: { status: SupportClassification | string }) {
  const meta = SUPPORT_META[status as SupportClassification] ?? {
    variant: "secondary" as const,
    label: status.toUpperCase(),
    icon: HelpCircle,
  };
  const Icon = meta.icon;

  return (
    <Badge variant={meta.variant}>
      <Icon className="h-3 w-3" aria-hidden="true" />
      {meta.label}
    </Badge>
  );
}
