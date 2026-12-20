import { StatusIndicator, type StatusTone } from "@/components/ui/status-indicator";
import type { IntegrationStatus } from "@/types/integration";

interface IntegrationStatusBadgeProps {
  status: IntegrationStatus;
}

const STATUS_CONFIG: Record<IntegrationStatus, { tone: StatusTone; label: string }> = {
  active: { tone: "healthy", label: "Active" },
  suspended: { tone: "warning", label: "Suspended" },
  revoked: { tone: "error", label: "Revoked" },
  error: { tone: "error", label: "Error" },
};

export function IntegrationStatusBadge({ status }: IntegrationStatusBadgeProps) {
  const cfg = STATUS_CONFIG[status] ?? { tone: "neutral", label: status };
  return <StatusIndicator tone={cfg.tone} label={cfg.label} />;
}
