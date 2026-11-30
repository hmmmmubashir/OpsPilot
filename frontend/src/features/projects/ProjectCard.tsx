import { Link } from "react-router-dom";
import { ArrowUpRight, FolderKanban } from "lucide-react";

import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { ProjectStatusBadge } from "@/features/projects/ProjectStatusBadge";
import type { Project } from "@/types/project";

interface ProjectCardProps {
  project: Project;
}

export function ProjectCard({ project }: ProjectCardProps) {
  const updatedLabel = new Date(project.updated_at).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
  });

  return (
    <Link
      to={`/projects/${project.id}`}
      className="group block rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
    >
      <Card className="flex h-full flex-col transition-colors group-hover:border-[var(--border-strong)] group-hover:bg-[var(--bg-surface-elevated)]/40">
        <CardHeader className="flex flex-row items-start justify-between gap-3 space-y-0">
          <div className="flex min-w-0 items-start gap-2.5">
            <div className="mt-0.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2 text-sky-400">
              <FolderKanban className="h-4 w-4" aria-hidden="true" />
            </div>
            <div className="min-w-0">
              <CardTitle className="truncate group-hover:text-sky-300">{project.name}</CardTitle>
              <CardDescription className="mt-0.5 truncate font-mono text-[11px]">
                {project.slug}
              </CardDescription>
            </div>
          </div>
          <ProjectStatusBadge status={project.status} />
        </CardHeader>

        <CardContent className="flex-1">
          <p className="line-clamp-2 text-xs leading-relaxed text-[var(--text-secondary)]">
            {project.description ?? "No description provided."}
          </p>
        </CardContent>

        <CardFooter className="justify-between text-[11px]">
          <span className="text-[var(--text-muted)]">Updated {updatedLabel}</span>
          <span className="inline-flex items-center gap-1 font-medium text-[var(--text-secondary)] group-hover:text-sky-300">
            Open
            <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
          </span>
        </CardFooter>
      </Card>
    </Link>
  );
}
