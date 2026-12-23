import { type FormEvent, useEffect, useState } from "react";
import { AlertCircle, GitCommit, Info, Loader2, Play, Sparkles } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { formatDateTime, shortSha } from "@/features/ingestion/formatters";
import { formatInvestigationApiError } from "@/features/investigations/formatters";
import { useRepositorySnapshots, useStartInvestigation } from "@/hooks/useInvestigations";
import type { Investigation, InvestigationSourceScope } from "@/types/investigation";
import type { Project } from "@/types/project";
import type { Repository } from "@/types/repository";

const EXAMPLE_PROMPTS = [
  "Investigate why authentication token validation is failing.",
  "Trace how payment processing flows through the backend.",
  "Identify the callers and dependencies of verify_request.",
  "Investigate the possible cause of downstream HTTP 503 retry failures.",
] as const;

const MIN_QUESTION_LEN = 3;
const MAX_QUESTION_LEN = 2000;

interface NewInvestigationCardProps {
  orgId: string;
  projects: Project[];
  selectedProjectId: string;
  onSelectProjectId?: (projectId: string) => void;
  repositories: Repository[];
  canStart: boolean;
  onStarted: (investigation: Investigation) => void;
}

export function NewInvestigationCard({
  orgId,
  projects,
  selectedProjectId,
  onSelectProjectId,
  repositories,
  canStart,
  onStarted,
}: NewInvestigationCardProps) {
  const [question, setQuestion] = useState("");
  const [repositoryId, setRepositoryId] = useState<string>("");
  const [snapshotId, setSnapshotId] = useState<string>("");
  const [sourceScope, setSourceScope] = useState<InvestigationSourceScope>("all");
  const [validationError, setValidationError] = useState<string | null>(null);

  const startMutation = useStartInvestigation(orgId, selectedProjectId);
  const snapshotsQuery = useRepositorySnapshots(
    orgId,
    selectedProjectId,
    repositoryId || null,
  );

  useEffect(() => {
    setRepositoryId("");
    setSnapshotId("");
    setValidationError(null);
    startMutation.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [orgId, selectedProjectId]);

  useEffect(() => {
    setSnapshotId("");
  }, [repositoryId]);

  const completeSnapshots = (snapshotsQuery.data?.items ?? []).filter(
    (snap) => snap.status === "complete",
  );
  const incompleteCount = (snapshotsQuery.data?.items ?? []).filter(
    (snap) => snap.status !== "complete",
  ).length;
  const selectedRepo = repositories.find((r) => r.id === repositoryId) ?? null;
  const selectedSnapshot = completeSnapshots.find((s) => s.id === snapshotId) ?? null;

  const trimmedLen = question.trim().length;
  const isSubmitting = startMutation.isPending;

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!canStart || isSubmitting) return;

    const clean = question.trim();
    if (clean.length < MIN_QUESTION_LEN) {
      setValidationError(
        `Please enter an investigation question of at least ${MIN_QUESTION_LEN} characters.`,
      );
      return;
    }
    if (clean.length > MAX_QUESTION_LEN) {
      setValidationError(`Question cannot exceed ${MAX_QUESTION_LEN} characters.`);
      return;
    }

    setValidationError(null);
    try {
      const created = await startMutation.mutateAsync({
        question: clean,
        repository_id: repositoryId || null,
        snapshot_id: repositoryId && snapshotId ? snapshotId : null,
        source_scope: sourceScope,
      });
      setQuestion("");
      onStarted(created);
    } catch {
      // Handled via startMutation.error
    }
  };

  const versionSummary = selectedSnapshot
    ? `Pinned to historical snapshot ${shortSha(selectedSnapshot.commit_sha)} (${selectedSnapshot.file_count} files)`
    : selectedRepo
      ? `Will investigate ${selectedRepo.full_name} at its latest complete repository snapshot (default branch: ${selectedRepo.default_branch}).`
      : "Will investigate across all complete repository snapshots and current extracted documentation in this project.";

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-sky-400" aria-hidden="true" />
              New Investigation
            </CardTitle>
            <CardDescription className="mt-1">
              Ask a natural-language question to trace causes across synced code, OSKE graphs, and
              uploaded docs.
            </CardDescription>
          </div>
          {!canStart && <Badge variant="secondary">Read-only Viewer</Badge>}
        </div>
      </CardHeader>
      <CardContent>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <label
                htmlFor="investigation-question"
                className="text-xs font-medium text-[var(--text-primary)]"
              >
                Investigation Question
              </label>
              <span className="font-mono text-[11px] text-[var(--text-muted)]">
                {question.length} / {MAX_QUESTION_LEN}
              </span>
            </div>
            <textarea
              id="investigation-question"
              name="question"
              rows={3}
              maxLength={MAX_QUESTION_LEN}
              value={question}
              onChange={(e) => {
                setQuestion(e.target.value);
                if (validationError) setValidationError(null);
              }}
              disabled={!canStart || isSubmitting || !selectedProjectId}
              placeholder="Describe a bug, failing behavior, exception, or code flow to investigate..."
              className="flex w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] disabled:cursor-not-allowed disabled:opacity-50"
            />

            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] text-[var(--text-muted)]">Examples:</span>
              {EXAMPLE_PROMPTS.map((example) => (
                <button
                  key={example}
                  type="button"
                  disabled={!canStart || isSubmitting}
                  onClick={() => {
                    setQuestion(example);
                    setValidationError(null);
                  }}
                  className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface-elevated)] px-2 py-0.5 text-[11px] text-[var(--text-secondary)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--text-primary)] disabled:pointer-events-none disabled:opacity-50"
                >
                  {example}
                </button>
              ))}
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {onSelectProjectId && (
              <div className="space-y-1.5">
                <label
                  htmlFor="investigation-project"
                  className="text-xs font-medium text-[var(--text-secondary)]"
                >
                  Project
                </label>
                <select
                  id="investigation-project"
                  aria-label="Investigation project"
                  value={selectedProjectId}
                  onChange={(e) => onSelectProjectId(e.target.value)}
                  disabled={isSubmitting || projects.length === 0}
                  className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]"
                >
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </div>
            )}

            <div className="space-y-1.5">
              <label
                htmlFor="investigation-repository"
                className="text-xs font-medium text-[var(--text-secondary)]"
              >
                Repository Scope
              </label>
              <select
                id="investigation-repository"
                aria-label="Repository scope"
                value={repositoryId}
                onChange={(e) => setRepositoryId(e.target.value)}
                disabled={!canStart || isSubmitting}
                className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]"
              >
                <option value="">All Project Sources</option>
                {repositories.map((repo) => (
                  <option key={repo.id} value={repo.id}>
                    {repo.full_name}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="investigation-source-scope"
                className="text-xs font-medium text-[var(--text-secondary)]"
              >
                Knowledge Scope
              </label>
              <select
                id="investigation-source-scope"
                aria-label="Knowledge scope"
                value={sourceScope}
                onChange={(e) => setSourceScope(e.target.value as InvestigationSourceScope)}
                disabled={!canStart || isSubmitting}
                className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]"
              >
                <option value="all">Code + Documentation</option>
                <option value="code">Source Code Only</option>
                <option value="docs">Documentation Only</option>
              </select>
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="investigation-snapshot"
                className="text-xs font-medium text-[var(--text-secondary)]"
              >
                Repository Snapshot
              </label>
              <select
                id="investigation-snapshot"
                aria-label="Repository snapshot"
                value={snapshotId}
                onChange={(e) => setSnapshotId(e.target.value)}
                disabled={!canStart || isSubmitting || !repositoryId || snapshotsQuery.isLoading}
                className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] disabled:opacity-50"
              >
                <option value="">
                  {!repositoryId
                    ? "Select repository to pin revision"
                    : snapshotsQuery.isLoading
                      ? "Loading snapshots..."
                      : "Latest complete snapshot"}
                </option>
                {completeSnapshots.map((snap) => (
                  <option key={snap.id} value={snap.id}>
                    {shortSha(snap.commit_sha)} ({snap.file_count} files ·{" "}
                    {formatDateTime(snap.created_at)})
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="flex items-start gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-xs text-[var(--text-secondary)]">
            {selectedSnapshot ? (
              <GitCommit className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-400" aria-hidden="true" />
            ) : (
              <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" aria-hidden="true" />
            )}
            <div>
              <p>{versionSummary}</p>
              {incompleteCount > 0 && repositoryId && (
                <p className="mt-0.5 text-[11px] text-amber-300/90">
                  {incompleteCount} incomplete snapshot(s) hidden because only complete snapshots
                  can be investigated safely.
                </p>
              )}
            </div>
          </div>

          {validationError && (
            <div
              role="alert"
              className="flex items-center gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
            >
              <AlertCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>{validationError}</span>
            </div>
          )}

          {startMutation.isError && (
            <div
              role="alert"
              className="flex items-center gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
            >
              <AlertCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>{formatInvestigationApiError(startMutation.error)}</span>
            </div>
          )}

          <div className="flex items-center justify-between gap-3">
            <p className="text-[11px] text-[var(--text-muted)]">
              {canStart
                ? "Runs asynchronously via OpsPilot's bounded LangGraph engine with citation verification."
                : "Viewers can read investigations and reports, but cannot launch new runs."}
            </p>
            <Button
              type="submit"
              disabled={!canStart || isSubmitting || !selectedProjectId || trimmedLen === 0}
            >
              {isSubmitting ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  Starting...
                </>
              ) : (
                <>
                  <Play className="h-4 w-4" aria-hidden="true" />
                  Start Investigation
                </>
              )}
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}
