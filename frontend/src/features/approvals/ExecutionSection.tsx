import { useState } from "react";
import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  ExternalLink,
  GitBranch,
  GitCommit,
  GitPullRequest,
  History,
  Loader2,
  Play,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ExecutionStatusBadge } from "@/features/approvals/ProposalStatusBadge";
import {
  useCancelExecution,
  useExecuteProposal,
  useExecutionAuditEvents,
  useProposalExecution,
  useRetryExecution,
} from "@/hooks/useApprovals";
import { cn } from "@/lib/utils";
import { ApiClientError } from "@/types/api";
import type { ActionProposalDetail, ExecutionStage } from "@/types/approval";

interface ExecutionSectionProps {
  orgId: string;
  proposal: ActionProposalDetail;
  isOwnerOrAdmin: boolean;
  isCreator: boolean;
}

const ORDERED_STAGES: Array<{ key: ExecutionStage; label: string }> = [
  { key: "QUEUED", label: "Queued" },
  { key: "PREFLIGHT", label: "Live Preflight" },
  { key: "BRANCH_OBJECTS_CREATED", label: "Commit Built" },
  { key: "BRANCH_CREATED", label: "Branch Created" },
  { key: "PULL_REQUEST_CREATED", label: "PR Opened" },
  { key: "REMOTE_VERIFIED", label: "Remote Verified" },
  { key: "COMPLETED", label: "Completed" },
];

export function ExecutionSection({
  orgId,
  proposal,
  isOwnerOrAdmin,
  isCreator,
}: ExecutionSectionProps) {
  const hasRecordedExecution =
    Boolean(proposal.execution) || proposal.execution_status !== "NOT_EXECUTED";

  const executionQuery = useProposalExecution(
    orgId,
    proposal.project_id,
    proposal.id,
    hasRecordedExecution,
  );
  const executionAuditQuery = useExecutionAuditEvents(
    orgId,
    proposal.project_id,
    proposal.id,
    hasRecordedExecution,
  );

  const executeMutation = useExecuteProposal(orgId);
  const cancelExecutionMutation = useCancelExecution(orgId);
  const retryExecutionMutation = useRetryExecution(orgId);

  const [confirmExecuteOpen, setConfirmExecuteOpen] = useState(false);
  const [execError, setExecError] = useState<string | null>(null);

  const execution = executionQuery.data ?? proposal.execution ?? null;
  const approvedHash = proposal.approved_payload_sha256 ?? proposal.payload_sha256;

  const canRequestExecution =
    proposal.status === "APPROVED" &&
    !execution &&
    isOwnerOrAdmin &&
    !isCreator &&
    proposal.integrity_verified &&
    proposal.baseline_eligible;

  const canCancelQueued =
    execution !== null &&
    execution.status === "QUEUED" &&
    execution.current_stage === "QUEUED" &&
    isOwnerOrAdmin;

  const canRetry =
    execution !== null &&
    (execution.status === "FAILED" || execution.status === "NEEDS_RECONCILIATION") &&
    isOwnerOrAdmin &&
    !isCreator;

  const runExecAction = async (fn: () => Promise<unknown>) => {
    setExecError(null);
    try {
      await fn();
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Controlled execution operation failed.";
      setExecError(msg);
    }
  };

  if (proposal.status !== "APPROVED" && !execution) {
    return null;
  }

  const stageIdx = execution
    ? ORDERED_STAGES.findIndex((s) => s.key === execution.current_stage)
    : -1;

  return (
    <>
      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle className="flex items-center gap-2 text-sm">
                <GitPullRequest className="h-4 w-4 text-sky-400" aria-hidden="true" />
                Controlled GitHub Execution
              </CardTitle>
              <CardDescription>
                Executes strictly against verified live GitHub state via a dedicated branch and pull
                request—never directly on {proposal.target_branch}.
              </CardDescription>
            </div>
            <ExecutionStatusBadge status={execution?.status ?? proposal.execution_status} />
          </div>
        </CardHeader>

        <CardContent className="space-y-4">
          {execError && (
            <div
              role="alert"
              className="rounded-md border border-rose-500/40 bg-rose-500/15 px-3 py-2 text-xs text-rose-200"
            >
              {execError}
            </div>
          )}

          {/* No execution triggered yet on an APPROVED proposal */}
          {!execution && proposal.status === "APPROVED" && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
              <div className="space-y-1 text-xs">
                <p className="font-medium text-[var(--text-primary)]">
                  Ready for controlled branch & Pull Request execution
                </p>
                {!proposal.baseline_eligible && proposal.baseline_eligibility_reason ? (
                  <p className="text-amber-300">{proposal.baseline_eligibility_reason}</p>
                ) : isCreator ? (
                  <p className="text-amber-300">
                    Separation of duties: the proposal author cannot trigger execution; an
                    independent owner or admin must authorize execution.
                  </p>
                ) : !isOwnerOrAdmin ? (
                  <p className="text-[var(--text-muted)]">
                    Only organization owners and admins may execute approved proposals.
                  </p>
                ) : (
                  <p className="text-[var(--text-secondary)]">
                    Requires live branch HEAD verification at{" "}
                    <span className="font-mono">{proposal.base_commit_sha.slice(0, 8)}</span>.
                  </p>
                )}
              </div>

              {isOwnerOrAdmin && !isCreator && (
                <Button
                  type="button"
                  disabled={!canRequestExecution || executeMutation.isPending}
                  onClick={() => {
                    setExecError(null);
                    setConfirmExecuteOpen(true);
                  }}
                >
                  <Play className="h-4 w-4" aria-hidden="true" />
                  Execute Approved Proposal
                </Button>
              )}
            </div>
          )}

          {/* Recorded execution live status, stepper & remote artifacts */}
          {execution && (
            <div className="space-y-4">
              {/* Stage Stepper */}
              <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4 lg:grid-cols-7">
                {ORDERED_STAGES.map((st, idx) => {
                  const isDone =
                    execution.status === "SUCCEEDED" ||
                    (stageIdx >= 0 && idx < stageIdx) ||
                    (idx === stageIdx && execution.current_stage === "COMPLETED");
                  const isActive = idx === stageIdx && execution.status === "RUNNING";
                  const isStoppedHere =
                    idx === stageIdx &&
                    (execution.status === "FAILED" ||
                      execution.status === "NEEDS_RECONCILIATION");
                  return (
                    <div
                      key={st.key}
                      className={cn(
                        "rounded border px-2 py-1.5 text-[11px] font-medium",
                        isDone && "border-emerald-500/40 bg-emerald-500/10 text-emerald-200",
                        isActive && "border-sky-500/50 bg-sky-500/15 text-sky-200",
                        isStoppedHere && "border-amber-500/50 bg-amber-500/15 text-amber-200",
                        !isDone &&
                          !isActive &&
                          !isStoppedHere &&
                          "border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-[var(--text-muted)]",
                      )}
                    >
                      <span className="block truncate">{st.label}</span>
                    </div>
                  );
                })}
              </div>

              {/* Needs Reconciliation / Failure Alert */}
              {execution.status === "NEEDS_RECONCILIATION" && (
                <div
                  role="alert"
                  className="flex items-start gap-2.5 rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2.5 text-xs text-amber-200"
                >
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
                  <div>
                    <p className="font-semibold">
                      Manual Reconciliation or Staged Retry Required
                      {execution.failure_code ? ` (${execution.failure_code})` : ""}
                    </p>
                    <p className="mt-0.5 text-amber-200/90">
                      {execution.failure_message ??
                        "Remote GitHub writes may already exist. Retrying resumes from the last verified stage without overwriting branches or creating duplicate PRs."}
                    </p>
                  </div>
                </div>
              )}

              {execution.status === "FAILED" && (
                <div
                  role="alert"
                  className="flex items-start gap-2.5 rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
                >
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-300" />
                  <div>
                    <p className="font-semibold">
                      Execution Failed
                      {execution.failure_code ? ` (${execution.failure_code})` : ""}
                    </p>
                    <p className="mt-0.5 text-rose-200/90">
                      {execution.failure_message ?? "Execution failed during preflight checks."}
                    </p>
                  </div>
                </div>
              )}

              {execution.status === "SUCCEEDED" && (
                <div
                  role="status"
                  className="flex items-start gap-2.5 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2.5 text-xs text-emerald-200"
                >
                  <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-300" />
                  <div>
                    <p className="font-semibold">Pull Request Created & Remotely Verified</p>
                    <p className="mt-0.5 text-emerald-200/85">
                      Verified branch HEAD, single-parent commit ancestry, exact tree diff, and PR
                      provenance markers.
                    </p>
                  </div>
                </div>
              )}

              {/* Resulting Artifacts Grid */}
              <div className="grid grid-cols-1 gap-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-xs sm:grid-cols-2">
                <div>
                  <span className="flex items-center gap-1 text-[var(--text-muted)]">
                    <GitBranch className="h-3.5 w-3.5" />
                    Delivery Branch
                  </span>
                  <p className="mt-0.5 break-all font-mono text-[var(--text-primary)]">
                    {execution.github_branch_name}
                  </p>
                </div>
                <div>
                  <span className="flex items-center gap-1 text-[var(--text-muted)]">
                    <GitCommit className="h-3.5 w-3.5" />
                    Resulting Commit SHA
                  </span>
                  <p className="mt-0.5 break-all font-mono text-[var(--text-primary)]">
                    {execution.resulting_commit_sha ?? "Pending commit creation"}
                  </p>
                </div>
                <div>
                  <span className="text-[var(--text-muted)]">Pull Request</span>
                  {execution.pull_request_url ? (
                    <a
                      href={execution.pull_request_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="mt-0.5 inline-flex items-center gap-1 font-mono font-medium text-sky-400 hover:underline"
                    >
                      PR #{execution.created_pull_request_number}
                      <ExternalLink className="h-3 w-3" aria-hidden="true" />
                    </a>
                  ) : (
                    <p className="mt-0.5 text-[var(--text-muted)]">Not yet opened</p>
                  )}
                </div>
                <div>
                  <span className="text-[var(--text-muted)]">Stage / Attempts</span>
                  <p className="mt-0.5 font-mono text-[var(--text-primary)]">
                    {execution.current_stage} · {execution.attempt_count} attempt
                    {execution.attempt_count === 1 ? "" : "s"}
                  </p>
                </div>
              </div>

              {/* Execution Controls (Cancel Queued / Retry) */}
              {(canCancelQueued || canRetry) && (
                <div className="flex flex-wrap items-center gap-2">
                  {canCancelQueued && (
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      disabled={cancelExecutionMutation.isPending}
                      onClick={() =>
                        void runExecAction(() =>
                          cancelExecutionMutation.mutateAsync({
                            projectId: proposal.project_id,
                            proposalId: proposal.id,
                            payload: { reason: "Cancelled by operator before worker start" },
                          }),
                        )
                      }
                    >
                      <Ban className="h-3.5 w-3.5" aria-hidden="true" />
                      {cancelExecutionMutation.isPending ? "Cancelling..." : "Cancel Queued Execution"}
                    </Button>
                  )}

                  {canRetry && (
                    <Button
                      type="button"
                      size="sm"
                      disabled={retryExecutionMutation.isPending}
                      onClick={() =>
                        void runExecAction(() =>
                          retryExecutionMutation.mutateAsync({
                            projectId: proposal.project_id,
                            proposalId: proposal.id,
                            payload: { expected_payload_sha256: approvedHash },
                          }),
                        )
                      }
                    >
                      <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                      {retryExecutionMutation.isPending
                        ? "Requeuing..."
                        : execution.status === "NEEDS_RECONCILIATION"
                          ? "Resume & Reconcile"
                          : "Retry Execution"}
                    </Button>
                  )}
                </div>
              )}

              {/* Execution Audit History */}
              {(executionAuditQuery.data?.items.length ?? 0) > 0 && (
                <div className="space-y-2 border-t border-[var(--border-subtle)] pt-3">
                  <p className="flex items-center gap-1.5 text-xs font-semibold text-[var(--text-primary)]">
                    <History className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                    Execution Audit Events
                  </p>
                  <ol className="space-y-1.5">
                    {executionAuditQuery.data?.items.map((ev) => (
                      <li
                        key={ev.id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 py-1.5 text-[11px]"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-[var(--text-muted)]">
                            #{ev.sequence_no}
                          </span>
                          <Badge variant="default" className="font-mono">
                            {ev.event_type}
                          </Badge>
                          <span className="font-mono text-[var(--text-secondary)]">
                            {ev.new_status} ({ev.new_stage})
                          </span>
                        </div>
                        <span className="text-[var(--text-muted)]">
                          {new Date(ev.created_at).toLocaleString()}
                        </span>
                      </li>
                    ))}
                  </ol>
                </div>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Explicit Execution Confirmation Dialog */}
      <Dialog open={confirmExecuteOpen} onOpenChange={setConfirmExecuteOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Confirm Controlled GitHub Execution</DialogTitle>
            <DialogDescription>
              OpsPilot will re-verify live GitHub state, create a dedicated non-default branch,
              apply ONLY the approved operations, and open a Pull Request. It never pushes directly
              to {proposal.target_branch}.
            </DialogDescription>
          </DialogHeader>

          <div className="mt-3 space-y-3 text-xs">
            <div className="grid grid-cols-2 gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5">
              <div>
                <span className="text-[var(--text-muted)]">Repository</span>
                <p className="mt-0.5 font-mono text-[var(--text-primary)]">
                  {proposal.repository_full_name ?? proposal.repository_id}
                </p>
              </div>
              <div>
                <span className="text-[var(--text-muted)]">Target Base Branch</span>
                <p className="mt-0.5 font-mono text-[var(--text-primary)]">
                  {proposal.target_branch}
                </p>
              </div>
              <div className="col-span-2">
                <span className="text-[var(--text-muted)]">Base Commit SHA</span>
                <p className="mt-0.5 break-all font-mono text-[var(--text-primary)]">
                  {proposal.base_commit_sha}
                </p>
              </div>
              <div className="col-span-2">
                <span className="text-[var(--text-muted)]">Approved Payload SHA-256</span>
                <p className="mt-0.5 break-all font-mono text-sky-300">{approvedHash}</p>
              </div>
              <div className="col-span-2">
                <span className="text-[var(--text-muted)]">Approved Operations</span>
                <p className="mt-0.5 font-mono text-[var(--text-primary)]">
                  +{proposal.file_counts.added} added · ~{proposal.file_counts.modified} modified · -
                  {proposal.file_counts.deleted} deleted ({proposal.file_counts.total_operations}{" "}
                  total)
                </p>
              </div>
            </div>

            <div className="flex items-start gap-2 rounded border border-sky-500/30 bg-sky-500/10 p-2.5 text-sky-200">
              <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-sky-300" />
              <span>
                Delivered via a dedicated branch + Pull Request after cryptographic digest and live
                blob verification.
              </span>
            </div>

            <div className="flex items-center justify-end gap-2 pt-1">
              <Button
                type="button"
                variant="secondary"
                onClick={() => setConfirmExecuteOpen(false)}
              >
                Cancel
              </Button>
              <Button
                type="button"
                disabled={executeMutation.isPending}
                onClick={() =>
                  void runExecAction(async () => {
                    await executeMutation.mutateAsync({
                      projectId: proposal.project_id,
                      proposalId: proposal.id,
                      payload: { expected_payload_sha256: approvedHash },
                      idempotencyKey: `ui-exec-${proposal.id}-${approvedHash.slice(0, 12)}`,
                    });
                    setConfirmExecuteOpen(false);
                  })
                }
              >
                {executeMutation.isPending ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                    Queuing...
                  </>
                ) : (
                  "Confirm & Queue Execution"
                )}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
