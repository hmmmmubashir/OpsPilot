import {
  CheckSquare,
  FolderGit2,
  FolderKanban,
  History,
  LayoutDashboard,
  Plug,
  SearchCode,
  Settings,
  type LucideIcon,
} from "lucide-react";

export interface NavItem {
  label: string;
  to: string;
  icon: LucideIcon;
  description: string;
}

export const NAV_ITEMS: NavItem[] = [
  {
    label: "Overview",
    to: "/",
    icon: LayoutDashboard,
    description: "Platform status, workspace readiness, and active organization projects.",
  },
  {
    label: "Projects",
    to: "/projects",
    icon: FolderKanban,
    description: "Organization-scoped projects for repositories, docs, and investigations.",
  },
  {
    label: "Repositories",
    to: "/repositories",
    icon: FolderGit2,
    description: "Connected GitHub repositories, indexing state, and source knowledge scope.",
  },
  {
    label: "Investigations",
    to: "/investigations",
    icon: SearchCode,
    description: "Evidence-backed multi-agent bug investigations and verification workspace.",
  },
  {
    label: "History",
    to: "/history",
    icon: History,
    description: "Persisted investigation runs, execution steps, and replay archive.",
  },
  {
    label: "Approvals",
    to: "/approvals",
    icon: CheckSquare,
    description: "Human review gate for proposed external repository write actions.",
  },
  {
    label: "Integrations",
    to: "/integrations",
    icon: Plug,
    description: "External provider connections supported by OpsPilot.",
  },
  {
    label: "Settings",
    to: "/settings",
    icon: Settings,
    description: "Organization, project, and local environment preferences.",
  },
];
