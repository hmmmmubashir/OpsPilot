import { Badge } from "@/components/ui/badge";
import type { ProjectStatus } from "@/types/project";

interface ProjectStatusBadgeProps {
  status: ProjectStatus;
}

export function ProjectStatusBadge({ status }: ProjectStatusBadgeProps) {
  if (status === "active") {
    return (
      <Badge variant="success" className="font-mono text-[10px] uppercase">
        active
      </Badge>
    );
  }
  return (
    <Badge variant="secondary" className="font-mono text-[10px] uppercase">
      archived
    </Badge>
  );
}
