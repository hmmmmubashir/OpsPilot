import { useEffect, useState } from "react";
import { Loader2, Plus, ShieldCheck } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useCreateAndMaybeSubmitProposal } from "@/hooks/useApprovals";
import { useRepositorySnapshots } from "@/hooks/useInvestigations";
import { useProjectRepositories } from "@/hooks/useRepositories";
import { ApiClientError } from "@/types/api";
import type { ActionProposalDetail, ProposalActionType } from "@/types/approval";
import type { Project } from "@/types/project";

interface CreateProposalDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  orgId: string;
  projects: Project[];
  initialProjectId?: string;
  onCreated: (proposal: ActionProposalDetail) => void;
}

const ACTION_TYPES: Array<{ value: ProposalActionType; label: string }> = [
  { value: "CREATE_FILE", label: "Create File (CREATE_FILE)" },
  { value: "MODIFY_FILE", label: "Modify File (MODIFY_FILE)" },
  { value: "DELETE_FILE", label: "Delete File (DELETE_FILE)" },
  { value: "CREATE_PULL_REQUEST", label: "Create Pull Request (CREATE_PULL_REQUEST)" },
];

export function CreateProposalDialog({
  open,
  onOpenChange,
  orgId,
  projects,
  initialProjectId,
  onCreated,
}: CreateProposalDialogProps) {
  const [projectId, setProjectId] = useState(initialProjectId || projects[0]?.id || "");
  const [repositoryId, setRepositoryId] = useState("");
  const [snapshotId, setSnapshotId] = useState("");
  const [actionType, setActionType] = useState<ProposalActionType>("CREATE_FILE");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [targetBranch, setTargetBranch] = useState("main");
  const [baseCommitSha, setBaseCommitSha] = useState("");
  const [filePath, setFilePath] = useState("");
  const [expectedBlobSha, setExpectedBlobSha] = useState("");
  const [proposedContent, setProposedContent] = useState("");
  const [unifiedDiff, setUnifiedDiff] = useState("");
  const [prTitle, setPrTitle] = useState("");
  const [prBody, setPrBody] = useState("");
  const [prHeadBranch, setPrHeadBranch] = useState("fix/proposal");
  const [autoSubmit, setAutoSubmit] = useState(true);
  const [formError, setFormError] = useState<string | null>(null);

  const reposQuery = useProjectRepositories(orgId, projectId || undefined, { limit: 100 });
  const repositories = reposQuery.data?.items ?? [];
  const selectedRepo = repositories.find((r) => r.id === repositoryId) ?? null;

  const snapshotsQuery = useRepositorySnapshots(
    orgId,
    projectId || undefined,
    repositoryId || undefined,
  );
  const completeSnapshots = (snapshotsQuery.data?.items ?? []).filter(
    (s) => s.status === "complete",
  );

  const createMutation = useCreateAndMaybeSubmitProposal(orgId);

  useEffect(() => {
    if (!projectId && projects.length > 0) {
      setProjectId(initialProjectId || projects[0].id);
    }
  }, [initialProjectId, projectId, projects]);

  useEffect(() => {
    if (repositories.length > 0 && !repositories.some((r) => r.id === repositoryId)) {
      const first = repositories[0];
      setRepositoryId(first.id);
      setSnapshotId("");
      setTargetBranch(first.default_branch || "main");
      setBaseCommitSha(first.last_indexed_commit_sha || "");
    }
  }, [repositories, repositoryId]);

  useEffect(() => {
    if (selectedRepo) {
      setTargetBranch(selectedRepo.default_branch || "main");
    }
  }, [selectedRepo]);

  useEffect(() => {
    if (completeSnapshots.length === 0) {
      if (snapshotId) {
        setSnapshotId("");
      }
      return;
    }
    if (!completeSnapshots.some((s) => s.id === snapshotId)) {
      const latest = completeSnapshots[0];
      setSnapshotId(latest.id);
      setBaseCommitSha(latest.commit_sha);
    }
  }, [completeSnapshots, snapshotId]);

  const handleSnapshotChange = (nextSnapId: string) => {
    setSnapshotId(nextSnapId);
    const snap = completeSnapshots.find((s) => s.id === nextSnapId);
    if (snap) {
      setBaseCommitSha(snap.commit_sha);
    }
  };

  const resetForm = () => {
    setTitle("");
    setDescription("");
    setFilePath("");
    setExpectedBlobSha("");
    setProposedContent("");
    setUnifiedDiff("");
    setPrTitle("");
    setPrBody("");
    setFormError(null);
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setFormError(null);

    if (!projectId || !repositoryId) {
      setFormError("Select a project and connected repository.");
      return;
    }
    if (!snapshotId) {
      setFormError(
        "A verified complete repository snapshot is required to anchor a proposal.",
      );
      return;
    }

    const opType =
      actionType === "CREATE_PULL_REQUEST" ? "MODIFY_FILE" : actionType;

    try {
      const created = await createMutation.mutateAsync({
        projectId,
        autoSubmit,
        payload: {
          repository_id: repositoryId,
          source_snapshot_id: snapshotId,
          action_type: actionType,
          title: title.trim(),
          description: description.trim(),
          target_branch: targetBranch.trim(),
          base_commit_sha: baseCommitSha.trim(),
          file_operations: [
            {
              path: filePath.trim(),
              operation_type: opType,
              expected_blob_sha:
                opType === "CREATE_FILE" ? null : expectedBlobSha.trim() || null,
              proposed_content:
                opType === "DELETE_FILE" ? null : proposedContent || null,
              unified_diff: unifiedDiff.trim() || null,
            },
          ],
          pull_request:
            actionType === "CREATE_PULL_REQUEST"
              ? {
                  title: prTitle.trim() || title.trim(),
                  body: prBody.trim() || description.trim(),
                  head_branch: prHeadBranch.trim(),
                  base_branch: targetBranch.trim(),
                  draft: true,
                }
              : null,
        },
      });
      resetForm();
      onCreated(created);
      onOpenChange(false);
    } catch (err) {
      const message =
        err instanceof ApiClientError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Failed to create action proposal.";
      setFormError(message);
    }
  };

  const needsBlobSha = actionType !== "CREATE_FILE";

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Plus className="h-4 w-4 text-sky-400" aria-hidden="true" />
            New Action Proposal
          </DialogTitle>
          <DialogDescription>
            Create a cryptographically hashed repository modification proposal for human review. No
            GitHub write operations execute in Milestone 1.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="mt-4 space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
                Project
              </label>
              <select
                aria-label="Proposal project"
                value={projectId}
                onChange={(e) => {
                  setProjectId(e.target.value);
                  setRepositoryId("");
                  setSnapshotId("");
                }}
                className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-sm text-[var(--text-primary)]"
              >
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
                Repository
              </label>
              <select
                aria-label="Proposal repository"
                value={repositoryId}
                onChange={(e) => setRepositoryId(e.target.value)}
                className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-sm text-[var(--text-primary)]"
              >
                {repositories.length === 0 ? (
                  <option value="">No linked repositories</option>
                ) : (
                  repositories.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.full_name}
                    </option>
                  ))
                )}
              </select>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
                Action Type
              </label>
              <select
                aria-label="Proposal action type"
                value={actionType}
                onChange={(e) => setActionType(e.target.value as ProposalActionType)}
                className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-sm text-[var(--text-primary)]"
              >
                {ACTION_TYPES.map((item) => (
                  <option key={item.value} value={item.value}>
                    {item.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
                Baseline Complete Snapshot
              </label>
              <select
                aria-label="Baseline snapshot"
                value={snapshotId}
                onChange={(e) => handleSnapshotChange(e.target.value)}
                required
                className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-sm text-[var(--text-primary)]"
              >
                {completeSnapshots.length === 0 ? (
                  <option value="">No complete snapshots available</option>
                ) : (
                  completeSnapshots.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.commit_sha.slice(0, 8)} ({s.file_count} files)
                    </option>
                  ))
                )}
              </select>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
                Target Branch (Default Branch Only)
              </label>
              <Input
                value={targetBranch}
                readOnly
                aria-label="Target branch"
                placeholder="main"
                className="bg-[var(--bg-canvas)] text-[var(--text-secondary)]"
                required
              />
              <p className="mt-1 text-[11px] text-[var(--text-muted)]">
                Milestone 1 restricts proposals to the repository default branch.
              </p>
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
                Base Commit SHA
              </label>
              <Input
                value={baseCommitSha}
                onChange={(e) => setBaseCommitSha(e.target.value)}
                placeholder="40-char commit SHA"
                className="font-mono text-xs"
                required
              />
            </div>
          </div>

          <div>
            <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
              Proposal Title
            </label>
            <Input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g., Enforce strict audience validation in auth middleware"
              required
            />
          </div>

          <div>
            <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
              Rationale & Summary
            </label>
            <textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={2}
              placeholder="Describe the proposed change and review scope..."
              className="w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-sm text-[var(--text-primary)]"
              required
            />
          </div>

          <div className="space-y-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
            <p className="text-xs font-semibold text-[var(--text-primary)]">
              Proposed File Operation
            </p>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-xs text-[var(--text-secondary)]">
                  Repository-Relative Path
                </label>
                <Input
                  value={filePath}
                  onChange={(e) => setFilePath(e.target.value)}
                  placeholder="backend/app/core/security.py"
                  className="font-mono text-xs"
                  required
                />
              </div>
              {needsBlobSha && (
                <div>
                  <label className="mb-1 block text-xs text-[var(--text-secondary)]">
                    Expected Base Blob SHA
                  </label>
                  <Input
                    value={expectedBlobSha}
                    onChange={(e) => setExpectedBlobSha(e.target.value)}
                    placeholder="40-char git blob SHA"
                    className="font-mono text-xs"
                    required
                  />
                </div>
              )}
            </div>
            {actionType !== "DELETE_FILE" && (
              <div>
                <label className="mb-1 block text-xs text-[var(--text-secondary)]">
                  Proposed Content
                </label>
                <textarea
                  value={proposedContent}
                  onChange={(e) => setProposedContent(e.target.value)}
                  rows={4}
                  placeholder="Full normalized UTF-8 file content..."
                  className="w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 font-mono text-xs text-[var(--text-primary)]"
                  required={actionType === "CREATE_FILE"}
                />
              </div>
            )}
            <div>
              <label className="mb-1 block text-xs text-[var(--text-secondary)]">
                Unified Diff (Optional)
              </label>
              <textarea
                value={unifiedDiff}
                onChange={(e) => setUnifiedDiff(e.target.value)}
                rows={3}
                placeholder="--- a/file.py\n+++ b/file.py"
                className="w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 font-mono text-xs text-[var(--text-primary)]"
              />
            </div>
          </div>

          {actionType === "CREATE_PULL_REQUEST" && (
            <div className="space-y-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
              <p className="text-xs font-semibold text-[var(--text-primary)]">
                Pull Request Metadata
              </p>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Input
                  value={prTitle}
                  onChange={(e) => setPrTitle(e.target.value)}
                  placeholder="PR title (defaults to proposal title)"
                />
                <Input
                  value={prHeadBranch}
                  onChange={(e) => setPrHeadBranch(e.target.value)}
                  placeholder="fix/proposal-branch"
                  className="font-mono text-xs"
                />
              </div>
              <textarea
                value={prBody}
                onChange={(e) => setPrBody(e.target.value)}
                rows={2}
                placeholder="PR description body..."
                className="w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-xs text-[var(--text-primary)]"
              />
            </div>
          )}

          <label className="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
            <input
              type="checkbox"
              checked={autoSubmit}
              onChange={(e) => setAutoSubmit(e.target.checked)}
              className="rounded border-[var(--border-strong)]"
            />
            Lock canonical payload SHA-256 and submit immediately for approval
          </label>

          {formError && (
            <div
              role="alert"
              className="rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
            >
              {formError}
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-2">
            <Button
              type="button"
              variant="secondary"
              onClick={() => onOpenChange(false)}
              disabled={createMutation.isPending}
            >
              Cancel
            </Button>
            <Button
              type="submit"
              disabled={createMutation.isPending || !repositoryId || !snapshotId}
            >
              {createMutation.isPending ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  Saving...
                </>
              ) : (
                <>
                  <ShieldCheck className="h-4 w-4" aria-hidden="true" />
                  {autoSubmit ? "Create & Submit" : "Save Draft"}
                </>
              )}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
