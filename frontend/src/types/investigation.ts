export type InvestigationStatus =
  | "queued"
  | "running"
  | "completed"
  | "partial"
  | "failed"
  | "cancelled";

export type InvestigationSourceScope = "all" | "code" | "docs";

export type SupportClassification =
  | "supported"
  | "partially_supported"
  | "unsupported"
  | "contradicted";

export type InvestigationSeverity = "critical" | "high" | "medium" | "low" | "info";

export type AgentStageName =
  | "request_validator"
  | "planner"
  | "researcher"
  | "hypothesis_analyst"
  | "evidence_verifier"
  | "report_composer";

export type InvestigationEventType =
  | "investigation.queued"
  | "investigation.started"
  | "agent.started"
  | "agent.completed"
  | "agent.failed"
  | "investigation.completed"
  | "investigation.partial"
  | "investigation.failed";

export function isActiveInvestigationStatus(status: string | null | undefined): boolean {
  return status === "queued" || status === "running";
}

export function isTerminalInvestigationStatus(status: string | null | undefined): boolean {
  return (
    status === "completed" ||
    status === "partial" ||
    status === "failed" ||
    status === "cancelled"
  );
}

export interface RepositorySnapshotSummary {
  id: string;
  organization_id: string;
  project_id: string;
  repository_id: string;
  branch_name: string | null;
  commit_sha: string;
  tree_sha: string;
  status: "complete" | "incomplete";
  file_count: number;
  expected_file_count: number;
  created_at: string;
}

export interface RepositorySnapshotListResponse {
  items: RepositorySnapshotSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface InvestigationCreatePayload {
  question: string;
  repository_id?: string | null;
  snapshot_id?: string | null;
  source_scope?: InvestigationSourceScope;
}

export interface Investigation {
  id: string;
  organization_id: string;
  project_id: string;
  repository_id: string | null;
  snapshot_id: string | null;
  resolved_snapshot_id: string | null;
  resolved_commit_sha: string | null;
  created_by_user_id: string | null;
  question: string;
  source_scope: InvestigationSourceScope;
  status: InvestigationStatus;
  current_stage: string | null;
  evidence_count: number;
  finding_count: number;
  supported_finding_count: number;
  duration_ms: number | null;
  retryable: boolean;
  job_id: string | null;
  job_status: string | null;
  attempt_count: number;
  max_attempts: number;
  error_code: string | null;
  error_message: string | null;
  execution_metadata: Record<string, unknown>;
  warnings: string[];
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface InvestigationListParams {
  status?: InvestigationStatus;
  repository_id?: string;
  limit?: number;
  offset?: number;
}

export interface InvestigationListResponse {
  items: Investigation[];
  total: number;
  limit: number;
  offset: number;
}

export interface InvestigationAgentStep {
  id: string;
  step_order: number;
  agent_name: AgentStageName | string;
  iteration_number: number;
  status: string;
  summary: string;
  tool_calls_count: number;
  prompt_tokens: number;
  completion_tokens: number;
  duration_ms: number;
  warnings: string[];
  created_at: string;
}

export interface InvestigationProgressEvent {
  id: string;
  sequence_no: number;
  event_type: InvestigationEventType | string;
  agent_name: AgentStageName | string | null;
  iteration_number: number;
  status: string;
  message: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface InvestigationStepsResponse {
  investigation_id: string;
  status: InvestigationStatus;
  job_id: string | null;
  job_status: string | null;
  attempt_count: number;
  max_attempts: number;
  execution_metadata: Record<string, unknown>;
  steps: InvestigationAgentStep[];
  events: InvestigationProgressEvent[];
}

export interface ValidatedCitation {
  evidence_ref: string;
  evidence_item_id: string;
  chunk_id: string;
  document_id: string;
  document_version_id: string;
  repository_id: string | null;
  repository_snapshot_id: string | null;
  file_path: string;
  source_type: string;
  language: string | null;
  start_line: number;
  end_line: number;
  commit_sha: string | null;
  git_blob_sha: string | null;
  relevance_note: string;
}

export interface InvestigationEvidenceItem {
  id: string;
  evidence_ref: string;
  document_id: string;
  document_version_id: string;
  document_chunk_id: string | null;
  repository_id: string | null;
  repository_snapshot_id: string | null;
  file_path: string;
  source_type: string;
  language: string | null;
  start_line: number;
  end_line: number;
  commit_sha: string | null;
  git_blob_sha: string | null;
  excerpt: string;
  rrf_score: number;
  retrieval_lanes: string[];
}

export interface InvestigationFinding {
  id: string;
  finding_order: number;
  title: string;
  finding_type: "verified_finding" | "hypothesis" | "inference" | string;
  support_status: SupportClassification;
  severity: InvestigationSeverity;
  confidence_score: number;
  statement: string;
  observed_facts: string[];
  inferred_explanations: string[];
  verification_notes: string;
  citations: ValidatedCitation[];
}

export interface InvestigationPlanPayload {
  problem_summary?: string;
  search_queries?: Array<{
    query: string;
    rationale?: string;
    source_scope?: string;
  }>;
  target_symbols?: string[];
  doc_topics?: string[];
  reasoning_summary?: string;
}

export interface InvestigationReportResponse {
  investigation: Investigation;
  executive_summary: string;
  reasoning_summary: string;
  final_report_md: string;
  plan: InvestigationPlanPayload | null;
  findings: InvestigationFinding[];
  evidence: InvestigationEvidenceItem[];
  agent_steps: InvestigationAgentStep[];
  uncertainties: string[];
  warnings: string[];
}
