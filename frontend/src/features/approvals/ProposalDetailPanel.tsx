import { useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  FileCode2,
  GitBranch,
  History,
  Link2,
  Loader2,
  Lock,
  Send,
  ShieldAlert,
  ShieldCheck,
  XCircle,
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
import { Skeleton } from "@/components/ui/skeleton";
import { ExecutionSection } from "@/features/approvals/ExecutionSection";
import {
  ProposalActionBadge,
  ProposalStatusBadge,
} from "@/features/approvals/ProposalStatusBadge";
import {
  InvestigationStatusBadge,
  SupportStatusBadge,
} from "@/features/investigations/InvestigationStatusBadge";
import {
  useApproveProposal,
  useCancelProposal,
  useMarkProposalStale,
  useProposalAuditEvents,
  useProposalDetail,
  useRejectProposal,
  useSubmitProposal,
} from "@/hooks/useApprovals";
import { ApiClientError } from "@/types/api";
import type { MembershipRole } from "@/types/organization";

interface ProposalDetailPanelProps {
  orgId: string;
  projectId: string;
  proposalId: string;
  userRole: MembershipRole;
  currentUserId: string;
}

function formatDate(value: string | null): string {
  if (!value) return "—";
  return new Date(value).toLocaleString();
}

export function ProposalDetailPanel({
  orgId,
  projectId,
  proposalId,
  userRole,
  currentUserId,
}: ProposalDetailPanelProps) {
  const detailQuery = useProposalDetail(orgId, projectId, proposalId);
  const auditQuery = useProposalAuditEvents(orgId, projectId, proposalId);

  const submitMutation = useSubmitProposal(orgId);
  const approveMutation = useApproveProposal(orgId);
  const rejectMutation = useRejectProposal(orgId);
  const cancelMutation = useCancelProposal(orgId);
  const markStaleMutation = useMarkProposalStale(orgId);

  const [decisionMode, setDecisionMode] = useState<"approve" | "reject" | null>(null);
  const [decisionComment, setDecisionComment] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [showCanonicalJson, setShowCanonicalJson] = useState(false);

  if (detailQuery.isLoading) {
    return (
      <Card>
        <CardHeader className="space-y-2">
          <Skeleton className="h-6 w-2/3" />
          <Skeleton className="h-4 w-1/2" />
        </CardHeader>
        <CardContent className="space-y-4">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-40 w-full" />
        </CardContent>
      </Card>
    );
  }

  if (detailQuery.isError || !detailQuery.data) {
    return (
      <Card>
        <CardContent className="py-8 text-center">
          <p className="text-sm text-rose-300">
            {detailQuery.error?.message ?? "Failed to load proposal details."}
          </p>
          <Button
            variant="secondary"
            size="sm"
            className="mt-3"
            onClick={() => void detailQuery.refetch()}
          >
            Retry
          </Button>
        </CardContent>
      </Card>
    );
  }

  const proposal = detailQuery.data;
  const isOwnerOrAdmin = userRole === "owner" || userRole === "admin";
  const isCreator =
    proposal.requested_by_user_id !== null &&
    proposal.requested_by_user_id === currentUserId;
  const canReviewDecision =
    proposal.status === "PENDING_APPROVAL" &&
    isOwnerOrAdmin &&
    !isCreator &&
    proposal.integrity_verified;
  const approveBlockedByBaseline = !proposal.baseline_eligible;
  const canSubmitDraft =
    proposal.status === "DRAFT" &&
    (isOwnerOrAdmin || (userRole === "member" && isCreator));
  const submitBlockedByBaseline = !proposal.baseline_eligible;
  const canCancel =
    (proposal.status === "DRAFT" || proposal.status === "PENDING_APPROVAL") &&
    (isOwnerOrAdmin || (userRole === "member" && isCreator));

  const runAction = async (fn: () => Promise<unknown>) => {
    setActionError(null);
    try {
      await fn();
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Proposal transition failed.";
      setActionError(msg);
    }
  };

  const handleConfirmDecision = async () => {
    if (!decisionMode) return;
    await runAction(async () => {
      if (decisionMode === "approve") {
        await approveMutation.mutateAsync({
          projectId: proposal.project_id,
          proposalId: proposal.id,
          payload: {
            expected_payload_sha256: proposal.payload_sha256,
            comment: decisionComment.trim() || null,
          },
          idempotencyKey: `ui-approve-${proposal.id}-${proposal.payload_sha256.slice(0, 12)}`,
        });
      } else {
        await rejectMutation.mutateAsync({
          projectId: proposal.project_id,
          proposalId: proposal.id,
          payload: {
            expected_payload_sha256: proposal.payload_sha256,
            comment: decisionComment.trim() || null,
          },
          idempotencyKey: `ui-reject-${proposal.id}-${proposal.payload_sha256.slice(0, 12)}`,
        });
      }
      setDecisionMode(null);
      setDecisionComment("");
    });
  };

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className="space-y-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <ProposalStatusBadge status={proposal.status} />
                <ProposalActionBadge actionType={proposal.action_type} />
                <Badge
                  variant={proposal.integrity_verified ? "success" : "danger"}
                  className="font-mono"
                >
                  {proposal.integrity_verified ? (
                    <>
                      <ShieldCheck className="h-3 w-3" aria-hidden="true" />
                      SHA-256 Verified
                    </>
                  ) : (
                    <>
                      <ShieldAlert className="h-3 w-3" aria-hidden="true" />
                      Integrity Mismatch
                    </>
                  )}
                </Badge>
              </div>
              <CardTitle className="pt-1 text-lg">{proposal.title}</CardTitle>
              <CardDescription>{proposal.description}</CardDescription>
            </div>
          </div>

          {/* Explicit APPROVED-but-NOT-EXECUTED notice */}
          {proposal.status === "APPROVED" &&
            !proposal.execution &&
            proposal.execution_status === "NOT_EXECUTED" && (
              <div
                role="status"
                className="flex items-start gap-2.5 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2.5 text-xs text-emerald-200"
              >
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-300" />
                <div>
                  <p className="font-semibold">Approved — execution has not occurred.</p>
                  <p className="mt-0.5 text-emerald-200/80">
                    Bound to exact payload SHA-256{" "}
                    <span className="font-mono">
                      {proposal.approved_payload_sha256 ?? proposal.payload_sha256}
                    </span>
                    {proposal.reviewer_email ? ` by ${proposal.reviewer_email}` : ""}. Controlled
                    execution requires explicit authorization below and delivers changes via a
                    dedicated branch and pull request.
                  </p>
                </div>
              </div>
            )}

          {proposal.status === "EXPIRED" && (
            <div className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              <Clock className="mt-0.5 h-4 w-4 shrink-0" />
              <span>Proposal expired on {formatDate(proposal.expires_at)} and cannot be approved.</span>
            </div>
          )}

          {proposal.status === "STALE" && (
            <div className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>
                Proposal marked STALE{proposal.stale_reason ? `: ${proposal.stale_reason}` : "."}
              </span>
            </div>
          )}

          {!proposal.integrity_verified && (
            <div className="flex items-start gap-2 rounded-md border border-rose-500/40 bg-rose-500/15 px-3 py-2 text-xs text-rose-200">
              <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
              <span>
                Payload integrity check failed
                {proposal.integrity_error ? `: ${proposal.integrity_error}` : "."}
              </span>
            </div>
          )}

          {(proposal.status === "DRAFT" || proposal.status === "PENDING_APPROVAL") &&
            !proposal.baseline_eligible && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-md border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
              >
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>
                  {proposal.baseline_eligibility_reason ??
                    "Selected baseline snapshot is ineligible; regenerate this proposal against the latest complete snapshot."}
                </span>
              </div>
            )}
        </CardHeader>

        <CardContent className="space-y-5">
          {/* Metadata grid */}
          <div className="grid grid-cols-1 gap-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-xs sm:grid-cols-2">
            <div>
              <span className="text-[var(--text-muted)]">Repository</span>
              <p className="mt-0.5 font-mono text-[var(--text-primary)]">
                {proposal.repository_full_name ?? proposal.repository_id}
              </p>
            </div>
            <div>
              <span className="text-[var(--text-muted)]">Target Branch / Base Commit</span>
              <p className="mt-0.5 flex items-center gap-1.5 font-mono text-[var(--text-primary)]">
                <GitBranch className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                {proposal.target_branch} @ {proposal.base_commit_sha.slice(0, 10)}
              </p>
            </div>
            <div>
              <span className="text-[var(--text-muted)]">Snapshot Provenance & Freshness</span>
              <p className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[var(--text-primary)]">
                <span className="font-mono">
                  {proposal.source_snapshot_branch ?? "Unknown (Legacy)"} @{" "}
                  {proposal.base_commit_sha.slice(0, 8)}
                </span>
                <Badge variant={proposal.baseline_eligible ? "success" : "warning"}>
                  {proposal.snapshot_freshness === "INCOMPLETE_NEWER"
                    ? "INCOMPLETE_NEWER · Newer sync incomplete"
                    : proposal.snapshot_freshness === "SYNC_INPROGRESS"
                      ? "SYNC_INPROGRESS · Sync running"
                      : proposal.snapshot_freshness}{" "}
                  · {proposal.baseline_eligible ? "Eligible" : "Ineligible"}
                </Badge>
              </p>
              {proposal.latest_branch_snapshot_commit_sha &&
                (proposal.snapshot_freshness === "OUTDATED" ||
                  proposal.snapshot_freshness === "INCOMPLETE_NEWER") && (
                  <p className="mt-0.5 font-mono text-[11px] text-amber-200/90">
                    Latest on {proposal.target_branch}:{" "}
                    {proposal.latest_branch_snapshot_commit_sha.slice(0, 10)}
                    {proposal.snapshot_freshness === "INCOMPLETE_NEWER" ? " (incomplete)" : ""}
                  </p>
                )}
            </div>
            <div>
              <span className="text-[var(--text-muted)]">Requester</span>
              <p className="mt-0.5 text-[var(--text-primary)]">
                {proposal.requester_email ?? "Unknown"}
              </p>
            </div>
            <div>
              <span className="text-[var(--text-muted)]">Created / Expires</span>
              <p className="mt-0.5 text-[var(--text-primary)]">
                {formatDate(proposal.created_at)}
                {proposal.expires_at ? ` · Exp ${formatDate(proposal.expires_at)}` : ""}
              </p>
            </div>
            <div className="sm:col-span-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[var(--text-muted)]">
                  Canonical Payload SHA-256 (v{proposal.payload_schema_version})
                </span>
                {proposal.canonical_payload_snapshot && (
                  <button
                    type="button"
                    onClick={() => setShowCanonicalJson((prev) => !prev)}
                    className="text-[11px] font-medium text-sky-400 hover:underline"
                  >
                    {showCanonicalJson ? "Hide canonical snapshot" : "Inspect canonical snapshot"}
                  </button>
                )}
              </div>
              <p className="mt-0.5 break-all font-mono text-[11px] text-[var(--text-primary)]">
                {proposal.payload_sha256}
              </p>
              {showCanonicalJson && proposal.canonical_payload_snapshot && (
                <pre className="mt-2 max-h-48 overflow-auto rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2 font-mono text-[11px] text-[var(--text-secondary)]">
                  {proposal.canonical_payload_snapshot}
                </pre>
              )}
            </div>
          </div>

          {/* File change counts and typed operations */}
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
                <FileCode2 className="h-4 w-4 text-sky-400" aria-hidden="true" />
                Proposed File Operations
              </h3>
              <div className="flex items-center gap-2 font-mono text-xs">
                <Badge variant="success">+{proposal.file_counts.added} added</Badge>
                <Badge variant="info">~{proposal.file_counts.modified} modified</Badge>
                <Badge variant="danger">-{proposal.file_counts.deleted} deleted</Badge>
              </div>
            </div>

            <div className="space-y-2.5">
              {proposal.file_operations.map((op) => (
                <div
                  key={op.path}
                  className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono text-xs font-medium text-[var(--text-primary)]">
                      {op.path}
                    </span>
                    <div className="flex items-center gap-2">
                      {op.expected_blob_sha && (
                        <span className="font-mono text-[11px] text-[var(--text-muted)]">
                          base blob {op.expected_blob_sha.slice(0, 8)}
                        </span>
                      )}
                      <Badge variant="secondary" className="font-mono">
                        {op.operation_type}
                      </Badge>
                    </div>
                  </div>
                  {op.source_metadata?.summary && (
                    <p className="mt-1 text-xs text-[var(--text-secondary)]">
                      {op.source_metadata.summary}
                    </p>
                  )}
                  {(op.source_metadata?.finding_ref ||
                    (op.source_metadata?.evidence_refs?.length ?? 0) > 0) && (
                    <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px]">
                      {op.source_metadata?.finding_ref && (
                        <Badge variant="secondary" className="font-mono">
                          finding{" "}
                          {proposal.linked_findings?.find(
                            (f) => f.id === op.source_metadata?.finding_ref,
                          )?.title ?? op.source_metadata.finding_ref.slice(0, 8)}
                        </Badge>
                      )}
                      {op.source_metadata?.evidence_refs?.map((ref) => (
                        <Badge key={ref} variant="info" className="font-mono">
                          {ref}
                        </Badge>
                      ))}
                    </div>
                  )}
                  {op.unified_diff && (
                    <pre className="mt-2 max-h-56 overflow-auto rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2.5 font-mono text-[11px] text-sky-200">
                      {op.unified_diff}
                    </pre>
                  )}
                  {op.proposed_content && (
                    <pre className="mt-2 max-h-56 overflow-auto rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2.5 font-mono text-[11px] text-[var(--text-secondary)]">
                      {op.proposed_content}
                    </pre>
                  )}
                </div>
              ))}
            </div>
          </div>

          {/* Investigation, linked findings, and evidence provenance */}
          <div className="space-y-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="flex items-center gap-1.5 text-xs font-semibold text-[var(--text-primary)]">
                  <Link2 className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                  Investigation & Evidence Provenance
                </h3>
                {proposal.source_investigation_id ? (
                  <>
                    <Badge variant="info">Linked Investigation</Badge>
                    {proposal.source_investigation_status && (
                      <InvestigationStatusBadge status={proposal.source_investigation_status} />
                    )}
                  </>
                ) : (
                  <Badge variant="secondary">Standalone Proposal</Badge>
                )}
              </div>
              {proposal.source_investigation_id && (
                <Link
                  to={`/projects/${proposal.project_id}/investigations/${proposal.source_investigation_id}`}
                  className="font-mono text-xs text-sky-400 hover:underline"
                >
                  View Investigation {proposal.source_investigation_id.slice(0, 8)}
                </Link>
              )}
            </div>

            {proposal.source_investigation_id ? (
              <>
                {proposal.source_investigation_question && (
                  <p className="text-xs font-medium text-[var(--text-primary)]">
                    {proposal.source_investigation_question}
                  </p>
                )}

                {proposal.linked_findings && proposal.linked_findings.length > 0 ? (
                  <div className="space-y-1.5">
                    <p className="text-[11px] font-medium uppercase tracking-wide text-[var(--text-muted)]">
                      Linked Findings ({proposal.linked_findings.length})
                    </p>
                    <ul className="space-y-1.5">
                      {proposal.linked_findings.map((finding) => (
                        <li
                          key={finding.id}
                          className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1.5 text-xs"
                        >
                          <div className="flex flex-wrap items-center gap-2">
                            <SupportStatusBadge status={finding.support_status} />
                            <span className="font-medium text-[var(--text-primary)]">
                              {finding.title}
                            </span>
                          </div>
                          <Badge variant="secondary">
                            {finding.finding_type.replace(/_/g, " ")}
                          </Badge>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : proposal.finding_ids.length > 0 ? (
                  <p className="text-[11px] text-[var(--text-muted)]">
                    {proposal.finding_ids.length} linked finding(s) anchored to this proposal.
                  </p>
                ) : null}
              </>
            ) : (
              <p className="text-xs text-[var(--text-muted)]">
                Created independently without a linked repository investigation.
              </p>
            )}

            {proposal.evidence_references.length > 0 && (
              <div className="space-y-1.5">
                <p className="text-[11px] font-medium uppercase tracking-wide text-[var(--text-muted)]">
                  Supporting Evidence ({proposal.evidence_references.length})
                </p>
                <ul className="space-y-1.5 text-xs">
                  {proposal.evidence_references.map((ev) => (
                    <li
                      key={ev.evidence_id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1.5 font-mono text-[11px]"
                    >
                      <span className="text-sky-300">
                        [{ev.evidence_ref}] {ev.file_path}:{ev.start_line}-{ev.end_line}
                      </span>
                      {ev.commit_sha && (
                        <span className="text-[var(--text-muted)]">
                          commit {ev.commit_sha.slice(0, 8)}
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>

          {/* Review Controls + Separation of Duties Messaging */}
          <div className="space-y-3 border-t border-[var(--border-subtle)] pt-4">
            {proposal.status === "PENDING_APPROVAL" && isCreator && isOwnerOrAdmin && (
              <div className="flex items-center gap-2 rounded-md border border-amber-500/25 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                <Lock className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span>
                  Separation of duties: you requested this proposal and cannot approve it yourself.
                  Another organization Owner or Admin must review it.
                </span>
              </div>
            )}

            {proposal.status === "PENDING_APPROVAL" && !isOwnerOrAdmin && (
              <div className="flex items-center gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-xs text-[var(--text-secondary)]">
                <Lock className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span>
                  Review decisions (Approve / Reject) require an organization Owner or Admin role.
                </span>
              </div>
            )}

            {actionError && (
              <div
                role="alert"
                className="rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
              >
                {actionError}
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2">
              {canSubmitDraft && (
                <Button
                  type="button"
                  disabled={submitMutation.isPending || submitBlockedByBaseline}
                  onClick={() =>
                    void runAction(() =>
                      submitMutation.mutateAsync({
                        projectId: proposal.project_id,
                        proposalId: proposal.id,
                      }),
                    )
                  }
                >
                  {submitMutation.isPending ? (
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  ) : (
                    <Send className="h-4 w-4" aria-hidden="true" />
                  )}
                  Submit for Approval
                </Button>
              )}

              {canReviewDecision && (
                <>
                  <Button
                    type="button"
                    disabled={approveBlockedByBaseline}
                    onClick={() => {
                      setActionError(null);
                      setDecisionMode("approve");
                    }}
                  >
                    <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                    Approve Proposal
                  </Button>
                  <Button
                    type="button"
                    variant="destructive"
                    onClick={() => {
                      setActionError(null);
                      setDecisionMode("reject");
                    }}
                  >
                    <XCircle className="h-4 w-4" aria-hidden="true" />
                    Reject Proposal
                  </Button>
                </>
              )}

              {canCancel && (
                <Button
                  type="button"
                  variant="secondary"
                  disabled={cancelMutation.isPending}
                  onClick={() =>
                    void runAction(() =>
                      cancelMutation.mutateAsync({
                        projectId: proposal.project_id,
                        proposalId: proposal.id,
                        payload: { reason: "Cancelled from Approval Centre" },
                      }),
                    )
                  }
                >
                  Cancel Proposal
                </Button>
              )}

              {isOwnerOrAdmin &&
                (proposal.status === "PENDING_APPROVAL" ||
                  (proposal.status === "APPROVED" &&
                    proposal.execution_status !== "QUEUED" &&
                    proposal.execution_status !== "RUNNING" &&
                    proposal.execution_status !== "SUCCEEDED" &&
                    proposal.execution_status !== "NEEDS_RECONCILIATION")) && (
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={markStaleMutation.isPending}
                    onClick={() =>
                      void runAction(() =>
                        markStaleMutation.mutateAsync({
                          projectId: proposal.project_id,
                          proposalId: proposal.id,
                          payload: { reason: "Marked stale by reviewer during repository review" },
                        }),
                      )
                    }
                  >
                    Mark Stale
                  </Button>
                )}
            </div>
          </div>
        </CardContent>
      </Card>

      <ExecutionSection
        orgId={orgId}
        proposal={proposal}
        isOwnerOrAdmin={isOwnerOrAdmin}
        isCreator={isCreator}
      />

      {/* Immutable Audit History */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm">
            <History className="h-4 w-4 text-sky-400" aria-hidden="true" />
            Append-Only Audit Trail
          </CardTitle>
          <CardDescription>
            Database-protected lifecycle transitions recording actor, state transition, and hash.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {auditQuery.isLoading ? (
            <Skeleton className="h-20 w-full" />
          ) : (auditQuery.data?.items.length ?? 0) === 0 ? (
            <p className="text-xs text-[var(--text-muted)]">No audit events recorded.</p>
          ) : (
            <ol className="space-y-2">
              {auditQuery.data?.items.map((ev) => (
                <li
                  key={ev.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-xs"
                >
                  <div className="space-y-0.5">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-[11px] text-[var(--text-muted)]">
                        #{ev.sequence_no}
                      </span>
                      <Badge variant="default" className="font-mono">
                        {ev.event_type}
                      </Badge>
                      <span className="text-[var(--text-primary)]">
                        {ev.actor_email ?? "system"}
                      </span>
                    </div>
                    <p className="font-mono text-[11px] text-[var(--text-muted)]">
                      {ev.previous_status ?? "NONE"} {"->"} {ev.new_status} · sha256:{" "}
                      {ev.payload_sha256.slice(0, 12)}
                    </p>
                  </div>
                  <span className="text-[11px] text-[var(--text-muted)]">
                    {formatDate(ev.created_at)}
                  </span>
                </li>
              ))}
            </ol>
          )}
        </CardContent>
      </Card>

      {/* Cryptographic Confirmation Dialog */}
      <Dialog
        open={decisionMode !== null}
        onOpenChange={(nextOpen) => {
          if (!nextOpen) {
            setDecisionMode(null);
            setDecisionComment("");
          }
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {decisionMode === "approve"
                ? "Confirm Proposal Approval"
                : "Confirm Proposal Rejection"}
            </DialogTitle>
            <DialogDescription>
              {decisionMode === "approve"
                ? "Your approval authorizes ONLY the exact reviewed payload SHA-256 below. Approval does not execute GitHub writes."
                : "Rejecting closes this proposal against the exact payload SHA-256 below."}
            </DialogDescription>
          </DialogHeader>

          <div className="mt-3 space-y-3">
            <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5">
              <p className="text-[11px] text-[var(--text-muted)]">Authorized Payload SHA-256</p>
              <p className="mt-0.5 break-all font-mono text-xs text-sky-300">
                {proposal.payload_sha256}
              </p>
            </div>

            <div>
              <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
                Decision Comment (Optional)
              </label>
              <textarea
                aria-label="Decision comment"
                value={decisionComment}
                onChange={(e) => setDecisionComment(e.target.value)}
                rows={3}
                placeholder="Document review rationale..."
                className="w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-sm text-[var(--text-primary)]"
              />
            </div>

            <div className="flex items-center justify-end gap-2">
              <Button
                type="button"
                variant="secondary"
                onClick={() => {
                  setDecisionMode(null);
                  setDecisionComment("");
                }}
              >
                Cancel
              </Button>
              <Button
                type="button"
                variant={decisionMode === "reject" ? "destructive" : "default"}
                disabled={approveMutation.isPending || rejectMutation.isPending}
                onClick={() => void handleConfirmDecision()}
              >
                {approveMutation.isPending || rejectMutation.isPending ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                    Submitting...
                  </>
                ) : decisionMode === "approve" ? (
                  "Confirm Approve Hash"
                ) : (
                  "Confirm Reject"
                )}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
