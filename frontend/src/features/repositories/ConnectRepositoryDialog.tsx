import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertCircle,
  Check,
  ExternalLink,
  FolderGit2,
  GitBranch,
  Lock,
  Search,
  Unlock,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { formatGitHubIntegrationError } from "@/features/integrations/formatGitHubError";
import { useIntegrations } from "@/hooks/useIntegrations";
import { useProjects } from "@/hooks/useProjects";
import {
  useConnectRepository,
  useInstallationRepositories,
  useProjectRepositories,
} from "@/hooks/useRepositories";
import { cn } from "@/lib/utils";
import type { GitHubDiscoveredRepository } from "@/types/repository";

interface ConnectRepositoryDialogProps {
  orgId: string;
  projectId?: string;
  canManageIntegrations: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

const DISCOVERY_PAGE_SIZE = 10;

export function ConnectRepositoryDialog({
  orgId,
  projectId,
  canManageIntegrations,
  open,
  onOpenChange,
}: ConnectRepositoryDialogProps) {
  const integrationsQuery = useIntegrations(open ? orgId : null);
  const projectsQuery = useProjects(open && !projectId ? orgId : null, { limit: 100 });

  const integrations = integrationsQuery.data ?? [];
  const projects = projectsQuery.data?.items ?? [];

  const [selectedIntegrationId, setSelectedIntegrationId] = useState<string>("");
  const [selectedProjectId, setSelectedProjectId] = useState<string>(projectId ?? "");
  const [searchInput, setSearchInput] = useState("");
  const [page, setPage] = useState(1);
  const [selectedRepo, setSelectedRepo] = useState<GitHubDiscoveredRepository | null>(null);

  const effectiveProjectId = projectId ?? selectedProjectId;

  useEffect(() => {
    if (!open) return;
    if (projectId) {
      setSelectedProjectId(projectId);
    } else if (projects.length > 0 && !projects.some((p) => p.id === selectedProjectId)) {
      setSelectedProjectId(projects[0].id);
    }
  }, [open, projectId, projects, selectedProjectId]);

  useEffect(() => {
    if (!open) return;
    if (
      integrations.length > 0 &&
      !integrations.some((i) => i.id === selectedIntegrationId)
    ) {
      const preferred = integrations.find((i) => i.status === "active") ?? integrations[0];
      setSelectedIntegrationId(preferred.id);
    }
  }, [open, integrations, selectedIntegrationId]);

  const activeIntegration =
    integrations.find((item) => item.id === selectedIntegrationId) ?? null;

  const trimmedSearch = searchInput.trim();
  const discoveredQuery = useInstallationRepositories(
    orgId,
    selectedIntegrationId || null,
    {
      search: trimmedSearch || undefined,
      page,
      per_page: DISCOVERY_PAGE_SIZE,
    },
    open && Boolean(selectedIntegrationId),
  );

  const projectReposQuery = useProjectRepositories(
    orgId,
    effectiveProjectId || undefined,
    { limit: 100 },
  );
  const connectedGitHubRepoIds = new Set(
    (projectReposQuery.data?.items ?? []).map((repo) => repo.github_repo_id),
  );

  const connectMutation = useConnectRepository(orgId, effectiveProjectId || "");

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen) {
      setSearchInput("");
      setPage(1);
      setSelectedRepo(null);
      connectMutation.reset();
    }
    onOpenChange(nextOpen);
  }

  function handleSelectIntegration(nextId: string) {
    setSelectedIntegrationId(nextId);
    setPage(1);
    setSelectedRepo(null);
    connectMutation.reset();
  }

  async function handleConnect() {
    if (!selectedIntegrationId || !effectiveProjectId || !selectedRepo) return;
    try {
      await connectMutation.mutateAsync({
        integration_id: selectedIntegrationId,
        github_repo_id: selectedRepo.github_repo_id,
      });
      handleOpenChange(false);
    } catch {
      // Displayed via connectMutation.error
    }
  }

  const discoveredItems = discoveredQuery.data?.items ?? [];
  const totalDiscovered = discoveredQuery.data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(totalDiscovered / DISCOVERY_PAGE_SIZE));

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>Connect GitHub repository</DialogTitle>
          <DialogDescription>
            Choose a connected GitHub installation, browse authorized repositories, and link one
            to your OpsPilot project.
          </DialogDescription>
        </DialogHeader>

        <div className="mt-4 space-y-4">
          {connectMutation.error && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
              <span>{formatGitHubIntegrationError(connectMutation.error)}</span>
            </div>
          )}

          {integrationsQuery.isLoading ? (
            <Skeleton className="h-24 w-full rounded-md" />
          ) : integrations.length === 0 ? (
            <div className="rounded-lg border border-dashed border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-6 text-center">
              <GitBranch className="mx-auto h-6 w-6 text-[var(--text-muted)]" aria-hidden="true" />
              <p className="mt-2 text-sm font-medium text-[var(--text-primary)]">
                No GitHub App installations connected
              </p>
              <p className="mt-1 text-xs text-[var(--text-secondary)]">
                {canManageIntegrations
                  ? "Connect at least one GitHub App installation in Integrations before linking repositories."
                  : "Ask an organization Owner or Admin to connect a GitHub App installation first."}
              </p>
              {canManageIntegrations && (
                <Link
                  to="/integrations"
                  onClick={() => handleOpenChange(false)}
                  className="mt-4 inline-flex h-8 items-center justify-center rounded-md bg-[var(--accent-primary)] px-3 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)]"
                >
                  Go to Integrations
                </Link>
              )}
            </div>
          ) : (
            <>
              <div className={cn("grid gap-3", !projectId && "sm:grid-cols-2")}>
                <div className="space-y-1.5">
                  <label
                    htmlFor="connect-repo-installation"
                    className="block text-xs font-medium text-[var(--text-secondary)]"
                  >
                    GitHub installation
                  </label>
                  <select
                    id="connect-repo-installation"
                    value={selectedIntegrationId}
                    onChange={(event) => handleSelectIntegration(event.target.value)}
                    className="flex h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
                  >
                    {integrations.map((integ) => (
                      <option key={integ.id} value={integ.id}>
                        @{integ.external_account_login} (#{integ.installation_id}) — {integ.status}
                      </option>
                    ))}
                  </select>
                </div>

                {!projectId && (
                  <div className="space-y-1.5">
                    <label
                      htmlFor="connect-repo-project"
                      className="block text-xs font-medium text-[var(--text-secondary)]"
                    >
                      Target OpsPilot project
                    </label>
                    <select
                      id="connect-repo-project"
                      value={selectedProjectId}
                      onChange={(event) => {
                        setSelectedProjectId(event.target.value);
                        setSelectedRepo(null);
                        connectMutation.reset();
                      }}
                      className="flex h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
                    >
                      {projects.length === 0 ? (
                        <option value="">No projects in organization</option>
                      ) : (
                        projects.map((proj) => (
                          <option key={proj.id} value={proj.id}>
                            {proj.name} ({proj.slug})
                          </option>
                        ))
                      )}
                    </select>
                  </div>
                )}
              </div>

              {activeIntegration && activeIntegration.status !== "active" && (
                <div
                  role="alert"
                  className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2.5 text-xs text-amber-200"
                >
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
                  <span>
                    Selected installation is currently <strong>{activeIntegration.status}</strong>.
                    Resolve it on Integrations or pick another active installation.
                  </span>
                </div>
              )}

              <div className="relative">
                <Search
                  className="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]"
                  aria-hidden="true"
                />
                <Input
                  aria-label="Search GitHub repositories"
                  placeholder="Search accessible GitHub repositories..."
                  value={searchInput}
                  onChange={(event) => {
                    setSearchInput(event.target.value);
                    setPage(1);
                    setSelectedRepo(null);
                  }}
                  className="pl-8"
                />
              </div>

              {discoveredQuery.isLoading ? (
                <div className="space-y-2" aria-label="Loading accessible repositories">
                  <Skeleton className="h-14 w-full rounded-md" />
                  <Skeleton className="h-14 w-full rounded-md" />
                  <Skeleton className="h-14 w-full rounded-md" />
                </div>
              ) : discoveredQuery.isError ? (
                <div
                  role="alert"
                  className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-3 text-xs text-rose-200"
                >
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
                  <span>{formatGitHubIntegrationError(discoveredQuery.error)}</span>
                </div>
              ) : discoveredItems.length === 0 ? (
                <div className="rounded-md border border-dashed border-[var(--border-subtle)] bg-[var(--bg-canvas)] py-8 text-center">
                  <FolderGit2
                    className="mx-auto h-5 w-5 text-[var(--text-muted)]"
                    aria-hidden="true"
                  />
                  <p className="mt-2 text-xs font-medium text-[var(--text-primary)]">
                    No matching repositories found
                  </p>
                  <p className="mt-1 text-[11px] text-[var(--text-muted)]">
                    {trimmedSearch
                      ? "Try adjusting your search query."
                      : "Grant repository access in GitHub installation settings and refresh."}
                  </p>
                </div>
              ) : (
                <>
                  <ul
                    aria-label="Accessible GitHub repositories"
                    className="max-h-72 divide-y divide-[var(--border-subtle)] overflow-y-auto rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]"
                  >
                    {discoveredItems.map((repo) => {
                      const alreadyConnected = connectedGitHubRepoIds.has(repo.github_repo_id);
                      const isSelected = selectedRepo?.github_repo_id === repo.github_repo_id;

                      return (
                        <li key={repo.github_repo_id}>
                          <button
                            type="button"
                            disabled={alreadyConnected}
                            onClick={() => setSelectedRepo(repo)}
                            aria-pressed={isSelected}
                            className={cn(
                              "flex w-full items-start justify-between gap-3 px-3.5 py-2.5 text-left transition-colors",
                              alreadyConnected
                                ? "cursor-not-allowed opacity-60"
                                : "hover:bg-[var(--bg-surface-elevated)]/60",
                              isSelected && "bg-sky-500/10 ring-1 ring-inset ring-sky-500/40",
                            )}
                          >
                            <div className="min-w-0 flex-1 space-y-1">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="truncate font-mono text-xs font-medium text-[var(--text-primary)]">
                                  {repo.full_name}
                                </span>
                                <Badge variant="secondary" className="gap-1 text-[10px]">
                                  {repo.is_private ? (
                                    <>
                                      <Lock className="h-2.5 w-2.5" aria-hidden="true" />
                                      Private
                                    </>
                                  ) : (
                                    <>
                                      <Unlock className="h-2.5 w-2.5" aria-hidden="true" />
                                      Public
                                    </>
                                  )}
                                </Badge>
                                <Badge variant="secondary" className="font-mono text-[10px]">
                                  {repo.default_branch}
                                </Badge>
                                {alreadyConnected && (
                                  <Badge variant="success" className="text-[10px]">
                                    Already connected
                                  </Badge>
                                )}
                              </div>
                              {repo.description && (
                                <p className="line-clamp-1 text-[11px] text-[var(--text-secondary)]">
                                  {repo.description}
                                </p>
                              )}
                            </div>

                            <div className="flex shrink-0 items-center gap-2">
                              <a
                                href={repo.html_url}
                                target="_blank"
                                rel="noopener noreferrer"
                                aria-label={`Open ${repo.full_name} on GitHub`}
                                onClick={(event) => event.stopPropagation()}
                                className="rounded p-1 text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                              >
                                <ExternalLink className="h-3.5 w-3.5" />
                              </a>
                              {isSelected && (
                                <Check className="h-4 w-4 text-sky-400" aria-hidden="true" />
                              )}
                            </div>
                          </button>
                        </li>
                      );
                    })}
                  </ul>

                  <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
                    <span>
                      Page {page} of {totalPages} ({totalDiscovered}{" "}
                      {totalDiscovered === 1 ? "repository" : "repositories"})
                    </span>
                    <div className="flex items-center gap-2">
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={page <= 1 || discoveredQuery.isFetching}
                        onClick={() => setPage((prev) => Math.max(1, prev - 1))}
                      >
                        Previous
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={page >= totalPages || discoveredQuery.isFetching}
                        onClick={() => setPage((prev) => prev + 1)}
                      >
                        Next
                      </Button>
                    </div>
                  </div>
                </>
              )}
            </>
          )}
        </div>

        <DialogFooter>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => handleOpenChange(false)}
            disabled={connectMutation.isPending}
          >
            Cancel
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={
              !selectedRepo ||
              !selectedIntegrationId ||
              !effectiveProjectId ||
              connectMutation.isPending
            }
            onClick={handleConnect}
          >
            {connectMutation.isPending ? "Connecting..." : "Connect Repository"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
