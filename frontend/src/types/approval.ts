export type ProposalActionType =
  | "CREATE_FILE"
  | "MODIFY_FILE"
  | "DELETE_FILE"
  | "CREATE_PULL_REQUEST";

export type ProposalStatus =
  | "DRAFT"
  | "PENDING_APPROVAL"
  | "APPROVED"
  | "REJECTED"
  | "EXPIRED"
  | "CANCELLED"
  | "STALE";

export type ProposalAuditEventType =
  | "CREATED"
  | "SUBMITTED"
  | "APPROVED"
  | "REJECTED"
  | "CANCELLED"
  | "EXPIRED"
  | "MARKED_STALE";

export type ActionExecutionStatus =
  | "QUEUED"
  | "RUNNING"
  | "SUCCEEDED"
  | "FAILED"
  | "NEEDS_RECONCILIATION"
  | "CANCELLED";

export type ExecutionStatusBadgeValue = "NOT_EXECUTED" | ActionExecutionStatus;

export type ExecutionStage =
  | "QUEUED"
  | "PREFLIGHT"
  | "BRANCH_OBJECTS_CREATED"
  | "BRANCH_CREATED"
  | "PULL_REQUEST_CREATED"
  | "REMOTE_VERIFIED"
  | "COMPLETED";

export type ExecutionAuditEventType =
  | "EXECUTION_REQUESTED"
  | "EXECUTION_STARTED"
  | "STAGE_ADVANCED"
  | "EXECUTION_SUCCEEDED"
  | "EXECUTION_FAILED"
  | "NEEDS_RECONCILIATION"
  | "EXECUTION_RETRY_QUEUED"
  | "EXECUTION_CANCELLED"
  | "EXECUTION_RECONCILED";

export type SnapshotFreshness =
  | "CURRENT"
  | "OUTDATED"
  | "INCOMPLETE_NEWER"
  | "SYNC_INPROGRESS"
  | "UNKNOWN_BRANCH"
  | "BRANCH_MISMATCH"
  | "MISSING";

export interface FileOperationSourceMetadata {
  summary: string | null;
  language: string | null;
  finding_ref: string | null;
  evidence_refs: string[];
}

export interface ProposedFileOperation {
  path: string;
  operation_type: "CREATE_FILE" | "MODIFY_FILE" | "DELETE_FILE";
  expected_blob_sha?: string | null;
  proposed_content?: string | null;
  unified_diff?: string | null;
  encoding?: "utf-8";
  source_metadata?: FileOperationSourceMetadata;
}

export interface PullRequestProposalSpec {
  title: string;
  body: string;
  head_branch: string;
  base_branch: string;
  draft: boolean;
}

export interface EvidenceReferenceSnapshot {
  evidence_id: string;
  evidence_ref: string;
  document_id: string;
  document_version_id: string;
  repository_id: string | null;
  repository_snapshot_id: string | null;
  file_path: string;
  start_line: number;
  end_line: number;
  commit_sha: string | null;
  git_blob_sha: string | null;
}

export interface ProposalFindingSummary {
  id: string;
  title: string;
  support_status: string;
  finding_type: string;
}

export interface ActionProposalCounts {
  added: number;
  modified: number;
  deleted: number;
  total_operations: number;
}

export interface ActionProposalSummary {
  id: string;
  organization_id: string;
  project_id: string;
  repository_id: string;
  repository_full_name: string | null;
  requested_by_user_id: string | null;
  requester_email: string | null;
  requester_full_name: string | null;
  source_investigation_id: string | null;
  source_investigation_question?: string | null;
  source_investigation_status?: string | null;
  linked_findings_count?: number;
  source_snapshot_id: string | null;
  source_snapshot_branch: string | null;
  source_snapshot_status: string | null;
  latest_branch_snapshot_id: string | null;
  latest_branch_snapshot_commit_sha: string | null;
  snapshot_freshness: SnapshotFreshness;
  baseline_eligible: boolean;
  baseline_eligibility_reason: string | null;
  action_type: ProposalActionType;
  title: string;
  description: string;
  target_branch: string;
  base_commit_sha: string;
  payload_schema_version: string;
  payload_sha256: string;
  status: ProposalStatus;
  submitted_at: string | null;
  expires_at: string | null;
  reviewed_by_user_id: string | null;
  reviewer_email: string | null;
  reviewed_at: string | null;
  decision_comment: string | null;
  approved_payload_sha256: string | null;
  cancelled_by_user_id: string | null;
  cancelled_at: string | null;
  cancellation_reason: string | null;
  stale_at: string | null;
  stale_reason: string | null;
  execution_status: ExecutionStatusBadgeValue;
  integrity_verified: boolean;
  file_counts: ActionProposalCounts;
  created_at: string;
  updated_at: string;
}

export interface ActionExecution {
  id: string;
  organization_id: string;
  project_id: string;
  proposal_id: string;
  repository_id: string;
  requested_by_user_id: string | null;
  requester_email: string | null;
  approved_payload_sha256: string;
  idempotency_key: string;
  status: ActionExecutionStatus;
  current_stage: ExecutionStage;
  attempt_count: number;
  started_at: string | null;
  completed_at: string | null;
  failure_code: string | null;
  failure_message: string | null;
  github_repository_id: number;
  github_branch_name: string;
  target_branch: string;
  base_commit_sha: string;
  resulting_tree_sha: string | null;
  resulting_commit_sha: string | null;
  created_pull_request_number: number | null;
  pull_request_url: string | null;
  remote_verification_json: Record<string, unknown>;
  last_reconciled_at: string | null;
  cancelled_by_user_id: string | null;
  cancelled_at: string | null;
  cancellation_reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface ActionExecutionAuditEvent {
  id: string;
  organization_id: string;
  project_id: string;
  execution_id: string;
  proposal_id: string;
  sequence_no: number;
  event_type: ExecutionAuditEventType;
  actor_user_id: string | null;
  actor_email: string | null;
  previous_status: ActionExecutionStatus | null;
  new_status: ActionExecutionStatus;
  previous_stage: ExecutionStage | null;
  new_stage: ExecutionStage;
  approved_payload_sha256: string;
  metadata_json: Record<string, unknown>;
  created_at: string;
}

export interface ActionExecutionAuditEventListResponse {
  items: ActionExecutionAuditEvent[];
  total: number;
  limit: number;
  offset: number;
}

export interface ActionProposalExecutePayload {
  expected_payload_sha256?: string | null;
}

export interface ActionExecutionCancelPayload {
  reason?: string | null;
}

export interface ActionExecutionRetryPayload {
  expected_payload_sha256?: string | null;
}

export interface ActionProposalDetail extends ActionProposalSummary {
  file_operations: ProposedFileOperation[];
  pull_request: PullRequestProposalSpec | null;
  finding_ids: string[];
  linked_findings?: ProposalFindingSummary[];
  evidence_references: EvidenceReferenceSnapshot[];
  canonical_payload_snapshot: string | null;
  integrity_error: string | null;
  execution?: ActionExecution | null;
  execution_notice: string;
}

export interface ActionProposalListResponse {
  items: ActionProposalSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface ProposalAuditEvent {
  id: string;
  organization_id: string;
  project_id: string;
  proposal_id: string;
  sequence_no: number;
  event_type: ProposalAuditEventType;
  actor_user_id: string | null;
  actor_email: string | null;
  previous_status: ProposalStatus | null;
  new_status: ProposalStatus;
  payload_sha256: string;
  decision_metadata_json: Record<string, unknown>;
  created_at: string;
}

export interface ProposalAuditEventListResponse {
  items: ProposalAuditEvent[];
  total: number;
  limit: number;
  offset: number;
}

export interface ProposalListParams {
  project_id?: string;
  repository_id?: string;
  source_investigation_id?: string;
  status?: ProposalStatus;
  action_type?: ProposalActionType;
  limit?: number;
  offset?: number;
}

export interface ActionProposalCreatePayload {
  repository_id: string;
  source_investigation_id?: string | null;
  source_snapshot_id: string;
  action_type: ProposalActionType;
  title: string;
  description: string;
  target_branch: string;
  base_commit_sha: string;
  file_operations: ProposedFileOperation[];
  pull_request?: PullRequestProposalSpec | null;
  finding_ids?: string[];
  evidence_ids?: string[];
}

export interface ActionProposalDecisionPayload {
  expected_payload_sha256: string;
  comment?: string | null;
}

export interface ActionProposalCancelPayload {
  reason?: string | null;
}

export interface ActionProposalMarkStalePayload {
  reason: string;
}
