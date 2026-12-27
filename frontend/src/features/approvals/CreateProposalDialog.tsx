import { useEffect, useMemo, useReducer, useRef, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  FileSearch,
  GitCommit,
  Link2,
  Loader2,
  Plus,
  ShieldCheck,
  Trash2,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  InvestigationStatusBadge,
  SupportStatusBadge,
} from "@/features/investigations/InvestigationStatusBadge";
import { useCreateAndMaybeSubmitProposal } from "@/hooks/useApprovals";
import {
  useInvestigationDetail,
  useInvestigationReport,
  useProjectInvestigations,
  useRepositorySnapshots,
} from "@/hooks/useInvestigations";
import { useProjectRepositories } from "@/hooks/useRepositories";
import { useRepositorySyncJobs } from "@/hooks/useRepositorySync";
import { cn } from "@/lib/utils";
import { ApiClientError } from "@/types/api";
import type {
  ActionProposalDetail,
  ProposalActionType,
  ProposedFileOperation,
} from "@/types/approval";
import { isActiveIngestionStatus } from "@/types/ingestion";
import type { InvestigationEvidenceItem } from "@/types/investigation";
import type { Project } from "@/types/project";

export interface CreateProposalDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  orgId: string;
  projects: Project[];
  initialProjectId?: string;
  initialInvestigationId?: string;
  initialFindingId?: string;
  initialRepositoryId?: string;
  initialSnapshotId?: string;
  initialTitle?: string;
  initialDescription?: string;
  initialFilePath?: string;
  prefillNotice?: string | null;
  onCreated: (proposal: ActionProposalDetail) => void;
}

type FileOperationType = "CREATE_FILE" | "MODIFY_FILE" | "DELETE_FILE";

interface FileOperationDraft {
  id: string;
  path: string;
  operationType: FileOperationType;
  expectedBlobSha: string;
  proposedContent: string;
  unifiedDiff: string;
  findingRef: string;
  evidenceRefs: string[];
}

interface ProposalDraftState {
  actionType: ProposalActionType;
  selectedFindingIds: string[];
  selectedEvidenceIds: string[];
  fileOperations: FileOperationDraft[];
}

type ProposalDraftAction =
  | {
      type: "RESET";
      actionType: ProposalActionType;
      initialFindingId?: string;
      initialFilePath?: string;
    }
  | {
      type: "HYDRATE_PROVENANCE";
      findingIds: string[];
      evidenceIds: string[];
      initialFindingRef: string;
      initialEvidenceRefs: string[];
      suggestedFilePath?: string;
      suggestedOpType?: FileOperationType;
    }
  | { type: "CLEAR_PROVENANCE" }
  | { type: "SET_ACTION_TYPE"; actionType: ProposalActionType }
  | { type: "TOGGLE_FINDING"; findingId: string }
  | { type: "TOGGLE_EVIDENCE"; evidence: InvestigationEvidenceItem }
  | {
      type: "PRUNE_INCOMPATIBLE_EVIDENCE";
      allowedEvidenceIds: Set<string>;
      allowedEvidenceRefs: Set<string>;
    }
  | { type: "ADD_OPERATION" }
  | { type: "REMOVE_OPERATION"; id: string }
  | {
      type: "UPDATE_OPERATION";
      id: string;
      patch: Partial<Omit<FileOperationDraft, "id" | "evidenceRefs">>;
    }
  | {
      type: "TOGGLE_OP_EVIDENCE";
      opId: string;
      evidenceRef: string;
      allowedEvidenceRefs: Set<string>;
    }
  | {
      type: "ATTACH_ALL_EVIDENCE_TO_OP";
      opId: string;
      evidenceRefs: string[];
    }
  | { type: "CLEAR_OP_PROVENANCE"; opId: string };

const ACTION_TYPES: Array<{ value: ProposalActionType; label: string }> = [
  { value: "CREATE_FILE", label: "Create File (CREATE_FILE)" },
  { value: "MODIFY_FILE", label: "Modify File (MODIFY_FILE)" },
  { value: "DELETE_FILE", label: "Delete File (DELETE_FILE)" },
  { value: "CREATE_PULL_REQUEST", label: "Create Pull Request (CREATE_PULL_REQUEST)" },
];

function toFileOperationType(actionType: ProposalActionType): FileOperationType {
  return actionType === "CREATE_PULL_REQUEST" ? "MODIFY_FILE" : actionType;
}

function makeOperationDraft(
  id: string,
  overrides: Partial<FileOperationDraft> = {},
): FileOperationDraft {
  return {
    id,
    path: "",
    operationType: "CREATE_FILE",
    expectedBlobSha: "",
    proposedContent: "",
    unifiedDiff: "",
    findingRef: "",
    evidenceRefs: [],
    ...overrides,
  };
}

function createInitialDraftState(
  actionType: ProposalActionType,
  initialFindingId?: string,
  initialFilePath?: string,
): ProposalDraftState {
  return {
    actionType,
    selectedFindingIds: initialFindingId ? [initialFindingId] : [],
    selectedEvidenceIds: [],
    fileOperations: [
      makeOperationDraft("op-1", {
        path: initialFilePath || "",
        operationType: toFileOperationType(actionType),
        findingRef: initialFindingId || "",
        evidenceRefs: [],
      }),
    ],
  };
}

function proposalDraftReducer(
  state: ProposalDraftState,
  action: ProposalDraftAction,
): ProposalDraftState {
  switch (action.type) {
    case "RESET":
      return createInitialDraftState(
        action.actionType,
        action.initialFindingId,
        action.initialFilePath,
      );

    case "CLEAR_PROVENANCE":
      return {
        ...state,
        selectedFindingIds: [],
        selectedEvidenceIds: [],
        fileOperations: state.fileOperations.map((op) => ({
          ...op,
          findingRef: "",
          evidenceRefs: [],
        })),
      };

    case "HYDRATE_PROVENANCE": {
      const nextActionType: ProposalActionType =
        action.suggestedOpType && state.actionType === "CREATE_FILE"
          ? action.suggestedOpType
          : state.actionType;
      return {
        ...state,
        actionType: nextActionType,
        selectedFindingIds: action.findingIds,
        selectedEvidenceIds: action.evidenceIds,
        fileOperations: state.fileOperations.map((op, index) =>
          index === 0
            ? {
                ...op,
                path: op.path || action.suggestedFilePath || "",
                operationType:
                  action.suggestedOpType && op.operationType === "CREATE_FILE"
                    ? action.suggestedOpType
                    : op.operationType,
                findingRef: action.initialFindingRef,
                evidenceRefs: action.initialEvidenceRefs,
              }
            : {
                ...op,
                findingRef: action.findingIds.includes(op.findingRef) ? op.findingRef : "",
                evidenceRefs: op.evidenceRefs.filter((r) =>
                  action.initialEvidenceRefs.includes(r.toUpperCase()),
                ),
              },
        ),
      };
    }

    case "SET_ACTION_TYPE": {
      const mappedOpType = toFileOperationType(action.actionType);
      return {
        ...state,
        actionType: action.actionType,
        fileOperations:
          state.fileOperations.length === 1
            ? [{ ...state.fileOperations[0], operationType: mappedOpType }]
            : state.fileOperations,
      };
    }

    case "TOGGLE_FINDING": {
      const exists = state.selectedFindingIds.includes(action.findingId);
      const nextFindingIds = exists
        ? state.selectedFindingIds.filter((id) => id !== action.findingId)
        : [...state.selectedFindingIds, action.findingId];

      // Removing a finding synchronously clears any operation findingRef referencing it
      const nextOps = exists
        ? state.fileOperations.map((op) =>
            op.findingRef === action.findingId ? { ...op, findingRef: "" } : op,
          )
        : state.fileOperations;

      return {
        ...state,
        selectedFindingIds: nextFindingIds,
        fileOperations: nextOps,
      };
    }

    case "TOGGLE_EVIDENCE": {
      const exists = state.selectedEvidenceIds.includes(action.evidence.id);
      const upperRef = action.evidence.evidence_ref.toUpperCase();
      const nextEvidenceIds = exists
        ? state.selectedEvidenceIds.filter((id) => id !== action.evidence.id)
        : [...state.selectedEvidenceIds, action.evidence.id];

      // Removing an evidence item synchronously strips its evidence_ref from every operation
      const nextOps = exists
        ? state.fileOperations.map((op) => ({
            ...op,
            evidenceRefs: op.evidenceRefs.filter((ref) => ref.toUpperCase() !== upperRef),
          }))
        : state.fileOperations;

      return {
        ...state,
        selectedEvidenceIds: nextEvidenceIds,
        fileOperations: nextOps,
      };
    }

    case "PRUNE_INCOMPATIBLE_EVIDENCE": {
      const nextEvidenceIds = state.selectedEvidenceIds.filter((id) =>
        action.allowedEvidenceIds.has(id),
      );
      const nextOps = state.fileOperations.map((op) => ({
        ...op,
        evidenceRefs: op.evidenceRefs.filter((ref) =>
          action.allowedEvidenceRefs.has(ref.toUpperCase()),
        ),
      }));
      const unchangedIds =
        nextEvidenceIds.length === state.selectedEvidenceIds.length &&
        nextEvidenceIds.every((id, i) => id === state.selectedEvidenceIds[i]);
      const unchangedOps = nextOps.every(
        (op, i) =>
          op.evidenceRefs.length === state.fileOperations[i].evidenceRefs.length &&
          op.evidenceRefs.every((ref, j) => ref === state.fileOperations[i].evidenceRefs[j]),
      );
      if (unchangedIds && unchangedOps) {
        return state;
      }
      return {
        ...state,
        selectedEvidenceIds: nextEvidenceIds,
        fileOperations: nextOps,
      };
    }

    case "ADD_OPERATION": {
      if (state.fileOperations.length >= 20) return state;
      const nextId = `op-${Date.now()}-${state.fileOperations.length + 1}`;
      return {
        ...state,
        fileOperations: [
          ...state.fileOperations,
          makeOperationDraft(nextId, {
            operationType: toFileOperationType(state.actionType),
          }),
        ],
      };
    }

    case "REMOVE_OPERATION": {
      if (state.fileOperations.length <= 1) return state;
      return {
        ...state,
        fileOperations: state.fileOperations.filter((op) => op.id !== action.id),
      };
    }

    case "UPDATE_OPERATION":
      return {
        ...state,
        fileOperations: state.fileOperations.map((op) =>
          op.id === action.id ? { ...op, ...action.patch } : op,
        ),
      };

    case "TOGGLE_OP_EVIDENCE": {
      const upperRef = action.evidenceRef.toUpperCase();
      if (!action.allowedEvidenceRefs.has(upperRef)) {
        return state;
      }
      return {
        ...state,
        fileOperations: state.fileOperations.map((op) => {
          if (op.id !== action.opId) return op;
          const exists = op.evidenceRefs.includes(upperRef);
          const nextRefs = exists
            ? op.evidenceRefs.filter((r) => r !== upperRef)
            : [...op.evidenceRefs, upperRef].sort();
          return { ...op, evidenceRefs: nextRefs };
        }),
      };
    }

    case "ATTACH_ALL_EVIDENCE_TO_OP": {
      const uniqueSorted = Array.from(
        new Set(action.evidenceRefs.map((r) => r.toUpperCase())),
      ).sort();
      return {
        ...state,
        fileOperations: state.fileOperations.map((op) =>
          op.id === action.opId ? { ...op, evidenceRefs: uniqueSorted } : op,
        ),
      };
    }

    case "CLEAR_OP_PROVENANCE":
      return {
        ...state,
        fileOperations: state.fileOperations.map((op) =>
          op.id === action.opId ? { ...op, findingRef: "", evidenceRefs: [] } : op,
        ),
      };

    default:
      return state;
  }
}

function isEligibleInvestigationStatus(status: string | null | undefined): boolean {
  return status === "completed" || status === "partial";
}

function isEvidenceCompatible(
  item: InvestigationEvidenceItem,
  repositoryId: string,
  snapshotId: string,
): { compatible: boolean; reason: string | null } {
  if (item.repository_id === null) {
    return { compatible: true, reason: null };
  }
  if (!repositoryId || item.repository_id !== repositoryId) {
    return { compatible: false, reason: "Different repository" };
  }
  if (snapshotId && item.repository_snapshot_id && item.repository_snapshot_id !== snapshotId) {
    return { compatible: false, reason: "Different snapshot" };
  }
  return { compatible: true, reason: null };
}

export function CreateProposalDialog({
  open,
  onOpenChange,
  orgId,
  projects,
  initialProjectId,
  initialInvestigationId,
  initialFindingId,
  initialRepositoryId,
  initialSnapshotId,
  initialTitle,
  initialDescription,
  initialFilePath,
  prefillNotice,
  onCreated,
}: CreateProposalDialogProps) {
  const [projectId, setProjectId] = useState(initialProjectId || projects[0]?.id || "");
  const [sourceInvestigationId, setSourceInvestigationId] = useState(
    initialInvestigationId || "",
  );
  const [repositoryId, setRepositoryId] = useState(initialRepositoryId || "");
  const [snapshotId, setSnapshotId] = useState(initialSnapshotId || "");
  const [pinnedInvestigationSnapshotId, setPinnedInvestigationSnapshotId] = useState<string | null>(
    initialSnapshotId || null,
  );

  const initialDialogAction: ProposalActionType =
    initialFindingId || initialFilePath ? "MODIFY_FILE" : "CREATE_FILE";
  const [draft, dispatch] = useReducer(
    proposalDraftReducer,
    createInitialDraftState(initialDialogAction, initialFindingId, initialFilePath),
  );

  const [title, setTitle] = useState(initialTitle || "");
  const [description, setDescription] = useState(initialDescription || "");
  const [targetBranch, setTargetBranch] = useState("main");
  const [baseCommitSha, setBaseCommitSha] = useState("");
  const [prTitle, setPrTitle] = useState("");
  const [prBody, setPrBody] = useState("");
  const [prHeadBranch, setPrHeadBranch] = useState("fix/proposal");
  const [autoSubmit, setAutoSubmit] = useState(true);
  const [provenanceExpanded, setProvenanceExpanded] = useState(Boolean(initialInvestigationId));
  const [multiRepoNotice, setMultiRepoNotice] = useState<string | null>(null);
  const [contextWarning, setContextWarning] = useState<string | null>(prefillNotice ?? null);
  const [formError, setFormError] = useState<string | null>(null);

  const wasOpenRef = useRef(false);
  const prevOrgRef = useRef(orgId);
  const appliedReportKeyRef = useRef<string | null>(null);
  const hasExplicitRepoRef = useRef(Boolean(initialRepositoryId));

  // Reset cleanly whenever opening or switching organization so stale context never leaks
  useEffect(() => {
    const justOpened = open && !wasOpenRef.current;
    const orgChanged = prevOrgRef.current !== orgId;
    wasOpenRef.current = open;
    prevOrgRef.current = orgId;

    if (!open && !orgChanged) {
      appliedReportKeyRef.current = null;
      return;
    }

    if (justOpened || orgChanged) {
      appliedReportKeyRef.current = null;
      const validInitialProject =
        initialProjectId && projects.some((p) => p.id === initialProjectId)
          ? initialProjectId
          : projects[0]?.id || "";
      const projectMissing =
        Boolean(initialProjectId) &&
        projects.length > 0 &&
        !projects.some((p) => p.id === initialProjectId);

      setProjectId(validInitialProject);
      setSourceInvestigationId(projectMissing ? "" : initialInvestigationId || "");
      setRepositoryId(projectMissing ? "" : initialRepositoryId || "");
      setSnapshotId(projectMissing ? "" : initialSnapshotId || "");
      setPinnedInvestigationSnapshotId(projectMissing ? null : initialSnapshotId || null);
      hasExplicitRepoRef.current = Boolean(!projectMissing && initialRepositoryId);

      dispatch({
        type: "RESET",
        actionType: initialFindingId || initialFilePath ? "MODIFY_FILE" : "CREATE_FILE",
        initialFindingId: !projectMissing ? initialFindingId : undefined,
        initialFilePath: initialFilePath || "",
      });

      setTitle(initialTitle || "");
      setDescription(initialDescription || "");
      setTargetBranch("main");
      setBaseCommitSha("");
      setPrTitle("");
      setPrBody("");
      setPrHeadBranch("fix/proposal");
      setAutoSubmit(true);
      setProvenanceExpanded(Boolean(!projectMissing && initialInvestigationId));
      setMultiRepoNotice(null);
      setFormError(null);
      setContextWarning(
        projectMissing
          ? "Requested project from URL was not found or is inaccessible in this organization."
          : (prefillNotice ?? null),
      );
    }
  }, [
    open,
    orgId,
    projects,
    initialProjectId,
    initialInvestigationId,
    initialFindingId,
    initialRepositoryId,
    initialSnapshotId,
    initialTitle,
    initialDescription,
    initialFilePath,
    prefillNotice,
  ]);

  const activeProjectId = projectId || undefined;

  const reposQuery = useProjectRepositories(orgId, activeProjectId, { limit: 100 });
  const repositories = reposQuery.data?.items ?? [];
  const selectedRepo = repositories.find((r) => r.id === repositoryId) ?? null;

  const investigationsQuery = useProjectInvestigations(orgId, activeProjectId, { limit: 100 });
  const projectInvestigations = investigationsQuery.data?.items ?? [];
  const eligibleInvestigations = useMemo(
    () => projectInvestigations.filter((inv) => isEligibleInvestigationStatus(inv.status)),
    [projectInvestigations],
  );

  const selectedInvDetailQuery = useInvestigationDetail(
    orgId,
    open ? activeProjectId : undefined,
    open && sourceInvestigationId ? sourceInvestigationId : undefined,
  );
  const selectedInvestigation = selectedInvDetailQuery.data ?? null;

  const invInaccessible = Boolean(sourceInvestigationId && selectedInvDetailQuery.isError);
  const invStatusIneligible = Boolean(
    sourceInvestigationId &&
      selectedInvestigation &&
      !isEligibleInvestigationStatus(selectedInvestigation.status),
  );
  const investigationCanLoadReport = Boolean(
    open &&
      activeProjectId &&
      sourceInvestigationId &&
      !invInaccessible &&
      (!selectedInvestigation || isEligibleInvestigationStatus(selectedInvestigation.status)),
  );

  const reportQuery = useInvestigationReport(
    orgId,
    open ? activeProjectId : undefined,
    open && sourceInvestigationId ? sourceInvestigationId : undefined,
    investigationCanLoadReport,
  );
  const report = reportQuery.data ?? null;

  const snapshotsQuery = useRepositorySnapshots(
    orgId,
    activeProjectId,
    repositoryId || undefined,
  );
  const syncJobsQuery = useRepositorySyncJobs(
    orgId,
    activeProjectId,
    repositoryId || null,
    { limit: 5 },
    open && Boolean(projectId) && Boolean(repositoryId),
  );
  const allSnapshots = snapshotsQuery.data?.items ?? [];
  const activeSyncJob =
    (syncJobsQuery.data?.items ?? []).find((job) => isActiveIngestionStatus(job.status)) ?? null;
  const syncInProgress = Boolean(activeSyncJob) || selectedRepo?.index_status === "indexing";
  const defaultBranch = selectedRepo?.default_branch || targetBranch || "main";
  const latestBranchSnapshot =
    allSnapshots.find((s) => s.branch_name === defaultBranch) ?? null;
  const latestEligibleSnapshot =
    latestBranchSnapshot?.status === "complete" ? latestBranchSnapshot : null;

  const evaluateSnapshot = (snap: (typeof allSnapshots)[number] | null) => {
    if (!snap) {
      if (pinnedInvestigationSnapshotId && snapshotId === pinnedInvestigationSnapshotId) {
        return {
          eligible: false,
          freshnessLabel: "Snapshot unavailable",
          reason: `The investigation's pinned snapshot (${pinnedInvestigationSnapshotId.slice(0, 8)}...) is unavailable for this repository. Resolve the mismatch by choosing an eligible baseline snapshot below or re-running the investigation.`,
        };
      }
      return {
        eligible: false,
        freshnessLabel: "Missing",
        reason: `No complete verified snapshot exists on default branch '${defaultBranch}'. Sync and analyze the repository first.`,
      };
    }
    if (syncInProgress) {
      return {
        eligible: false,
        freshnessLabel: "Sync in progress",
        reason:
          "Repository synchronization is currently in progress. Wait for sync to finish before creating or submitting a proposal.",
      };
    }
    if (snap.status !== "complete") {
      return {
        eligible: false,
        freshnessLabel: "Incomplete",
        reason:
          "Selected snapshot is incomplete and cannot anchor a proposal. Retry repository synchronization first.",
      };
    }
    if (snap.branch_name === null) {
      return {
        eligible: false,
        freshnessLabel: "Unknown branch (Legacy)",
        reason:
          "Legacy snapshot lacks branch provenance and cannot be used as a proposal baseline. Run a fresh repository sync.",
      };
    }
    if (snap.branch_name !== defaultBranch) {
      return {
        eligible: false,
        freshnessLabel: `Wrong branch (${snap.branch_name})`,
        reason: `Snapshot branch '${snap.branch_name}' does not match repository default branch '${defaultBranch}'.`,
      };
    }
    if (latestBranchSnapshot && latestBranchSnapshot.status !== "complete") {
      return {
        eligible: false,
        freshnessLabel: "Incomplete newer",
        reason: `Latest snapshot ${latestBranchSnapshot.commit_sha.slice(0, 8)} on '${defaultBranch}' is ${latestBranchSnapshot.status}. Older complete snapshots cannot be used; retry synchronization and regenerate against a complete snapshot.`,
      };
    }
    if (latestEligibleSnapshot && snap.id !== latestEligibleSnapshot.id) {
      return {
        eligible: false,
        freshnessLabel: "Superseded (Stale)",
        reason: `Newer complete snapshot ${latestEligibleSnapshot.commit_sha.slice(0, 8)} exists for '${defaultBranch}'. Resolve this baseline mismatch before submitting, or re-run the investigation against the latest snapshot.`,
      };
    }
    return {
      eligible: true,
      freshnessLabel: "Latest eligible",
      reason: null,
    };
  };

  const selectedSnapshot = allSnapshots.find((s) => s.id === snapshotId) ?? null;
  const selectedSnapshotEval = evaluateSnapshot(selectedSnapshot);

  // Hydrate repository, snapshot, findings & citations once per selected investigation report
  useEffect(() => {
    if (!open || !sourceInvestigationId || !report || invStatusIneligible || invInaccessible) {
      return;
    }
    const key = `${orgId}:${projectId}:${sourceInvestigationId}:${initialFindingId ?? ""}`;
    if (appliedReportKeyRef.current === key) {
      return;
    }
    appliedReportKeyRef.current = key;

    const inv = report.investigation;
    const requestedFinding = initialFindingId
      ? report.findings.find((f) => f.id === initialFindingId)
      : undefined;

    if (initialFindingId && !requestedFinding) {
      setContextWarning("Requested finding from URL was not found in this investigation.");
    }

    let resolvedRepoId = initialRepositoryId || inv.repository_id || "";
    let resolvedSnapId = initialSnapshotId || inv.snapshot_id || inv.resolved_snapshot_id || "";
    let multiNotice: string | null = null;

    if (!resolvedRepoId) {
      const candidateItems = requestedFinding ? requestedFinding.citations : report.evidence;
      const distinctRepoIds = Array.from(
        new Set(
          candidateItems.map((item) => item.repository_id).filter((id): id is string => Boolean(id)),
        ),
      );
      if (distinctRepoIds.length === 1) {
        resolvedRepoId = distinctRepoIds[0];
        const distinctSnapIds = Array.from(
          new Set(
            candidateItems
              .filter((item) => item.repository_id === resolvedRepoId)
              .map((item) => item.repository_snapshot_id)
              .filter((id): id is string => Boolean(id)),
          ),
        );
        resolvedSnapId = distinctSnapIds.length === 1 ? distinctSnapIds[0] : "";
      } else if (distinctRepoIds.length > 1) {
        multiNotice =
          "This project-wide investigation references multiple repositories. Select the target repository you intend to modify before reviewing compatible evidence.";
        resolvedRepoId = "";
        resolvedSnapId = "";
      }
    }

    if (resolvedRepoId) {
      hasExplicitRepoRef.current = true;
      setRepositoryId(resolvedRepoId);
    } else if (multiNotice) {
      hasExplicitRepoRef.current = true;
      setRepositoryId("");
    }
    setMultiRepoNotice(multiNotice);

    if (resolvedSnapId) {
      setPinnedInvestigationSnapshotId(resolvedSnapId);
      setSnapshotId(resolvedSnapId);
      const matchingEv = report.evidence.find(
        (ev) => ev.repository_snapshot_id === resolvedSnapId && ev.commit_sha,
      );
      if (matchingEv?.commit_sha) {
        setBaseCommitSha(matchingEv.commit_sha);
      } else if (inv.resolved_commit_sha) {
        setBaseCommitSha(inv.resolved_commit_sha);
      }
    } else {
      setPinnedInvestigationSnapshotId(null);
    }

    if (requestedFinding) {
      const compatCites = requestedFinding.citations.filter((cite) => {
        if (cite.repository_id === null) return true;
        if (!resolvedRepoId || cite.repository_id !== resolvedRepoId) return false;
        if (
          resolvedSnapId &&
          cite.repository_snapshot_id &&
          cite.repository_snapshot_id !== resolvedSnapId
        ) {
          return false;
        }
        return true;
      });
      const firstRepoCite = compatCites.find((c) => c.source_type === "repo_file");
      dispatch({
        type: "HYDRATE_PROVENANCE",
        findingIds: [requestedFinding.id],
        evidenceIds: Array.from(new Set(compatCites.map((cite) => cite.evidence_item_id))),
        initialFindingRef: requestedFinding.id,
        initialEvidenceRefs: Array.from(
          new Set(compatCites.map((cite) => cite.evidence_ref.toUpperCase())),
        ).sort(),
        suggestedFilePath: firstRepoCite?.file_path,
        suggestedOpType: firstRepoCite ? "MODIFY_FILE" : undefined,
      });
      setTitle((prev) => prev || `Fix: ${requestedFinding.title}`.slice(0, 200));
      setDescription(
        (prev) =>
          prev ||
          `Grounded in investigation "${inv.question}" and finding "${requestedFinding.title}". ${requestedFinding.statement}`.slice(
            0,
            2000,
          ),
      );
    } else if (initialFindingId) {
      dispatch({ type: "CLEAR_PROVENANCE" });
    } else if (sourceInvestigationId) {
      setTitle((prev) => prev || `Remediation: ${inv.question}`.slice(0, 200));
      setDescription(
        (prev) => prev || `Proposed change grounded in investigation: ${inv.question}`.slice(0, 2000),
      );
    }
  }, [
    open,
    orgId,
    projectId,
    sourceInvestigationId,
    report,
    invInaccessible,
    invStatusIneligible,
    initialFindingId,
    initialRepositoryId,
    initialSnapshotId,
  ]);

  // Auto-select first repo ONLY for standalone / non-multi-repo flows
  useEffect(() => {
    if (repositories.length === 0) return;
    if (hasExplicitRepoRef.current) return;
    if (sourceInvestigationId && !appliedReportKeyRef.current) return;
    if (!repositories.some((r) => r.id === repositoryId)) {
      const first = repositories[0];
      setRepositoryId(first.id);
      setSnapshotId("");
      setTargetBranch(first.default_branch || "main");
      setBaseCommitSha(first.last_indexed_commit_sha || "");
    }
  }, [repositories, repositoryId, sourceInvestigationId]);

  useEffect(() => {
    if (selectedRepo) {
      setTargetBranch(selectedRepo.default_branch || "main");
    }
  }, [selectedRepo]);

  // Auto-select snapshot when NOT pinned to an explicit investigation snapshot
  useEffect(() => {
    if (!repositoryId) return;
    if (sourceInvestigationId && !appliedReportKeyRef.current) return;
    if (allSnapshots.length === 0) {
      if (snapshotId && !pinnedInvestigationSnapshotId) {
        setSnapshotId("");
      }
      return;
    }
    if (pinnedInvestigationSnapshotId && snapshotId === pinnedInvestigationSnapshotId) {
      const pinnedMatch = allSnapshots.find((s) => s.id === pinnedInvestigationSnapshotId);
      if (pinnedMatch && !baseCommitSha) {
        setBaseCommitSha(pinnedMatch.commit_sha);
      }
      return;
    }
    if (!allSnapshots.some((s) => s.id === snapshotId)) {
      const preferred = latestEligibleSnapshot ?? allSnapshots[0];
      setSnapshotId(preferred.id);
      setBaseCommitSha(preferred.commit_sha);
    }
  }, [
    repositoryId,
    sourceInvestigationId,
    allSnapshots,
    latestEligibleSnapshot,
    snapshotId,
    pinnedInvestigationSnapshotId,
    baseCommitSha,
  ]);

  const compatibleEvidenceMap = useMemo(() => {
    const map = new Map<string, { compatible: boolean; reason: string | null }>();
    if (!report) return map;
    for (const item of report.evidence) {
      map.set(item.id, isEvidenceCompatible(item, repositoryId, snapshotId));
    }
    return map;
  }, [report, repositoryId, snapshotId]);

  const pruneForNextContext = (nextRepoId: string, nextSnapId: string) => {
    if (!report) return;
    const allowedIds = new Set(
      report.evidence
        .filter((ev) => isEvidenceCompatible(ev, nextRepoId, nextSnapId).compatible)
        .map((ev) => ev.id),
    );
    const allowedRefs = new Set(
      report.evidence
        .filter((ev) => allowedIds.has(ev.id) && draft.selectedEvidenceIds.includes(ev.id))
        .map((ev) => ev.evidence_ref.toUpperCase()),
    );
    dispatch({
      type: "PRUNE_INCOMPATIBLE_EVIDENCE",
      allowedEvidenceIds: allowedIds,
      allowedEvidenceRefs: allowedRefs,
    });
  };

  const handleInvestigationChange = (nextInvId: string) => {
    appliedReportKeyRef.current = null;
    setSourceInvestigationId(nextInvId);
    dispatch({ type: "CLEAR_PROVENANCE" });
    setPinnedInvestigationSnapshotId(null);
    setMultiRepoNotice(null);
    setContextWarning(null);
    if (!nextInvId) {
      hasExplicitRepoRef.current = false;
      setProvenanceExpanded(false);
    } else {
      setProvenanceExpanded(true);
    }
  };

  const handleRepositoryChange = (nextRepoId: string) => {
    hasExplicitRepoRef.current = true;
    setRepositoryId(nextRepoId);
    setPinnedInvestigationSnapshotId(null);
    setSnapshotId("");
    setBaseCommitSha("");
    pruneForNextContext(nextRepoId, "");
  };

  const handleSnapshotChange = (nextSnapId: string) => {
    setSnapshotId(nextSnapId);
    if (pinnedInvestigationSnapshotId && nextSnapId !== pinnedInvestigationSnapshotId) {
      setPinnedInvestigationSnapshotId(null);
    }
    const snap = allSnapshots.find((s) => s.id === nextSnapId);
    if (snap) {
      setBaseCommitSha(snap.commit_sha);
    }
    pruneForNextContext(repositoryId, nextSnapId);
  };

  // Single authoritative validated provenance model driving BOTH Review Summary & POST payload
  const validatedProvenance = useMemo(() => {
    const isLinked = Boolean(sourceInvestigationId) && !invInaccessible && !invStatusIneligible;
    if (!isLinked) {
      return {
        isLinked: false,
        linkedFindings: [],
        linkedFindingIds: [] as string[],
        linkedEvidenceItems: [] as InvestigationEvidenceItem[],
        linkedEvidenceIds: [] as string[],
        allowedEvidenceRefs: new Set<string>(),
        operations: draft.fileOperations.map((op) => ({
          id: op.id,
          path: op.path.trim(),
          operationType: op.operationType,
          findingRef: null as string | null,
          findingTitle: null as string | null,
          evidenceRefs: [] as string[],
          hasProvenance: false,
        })),
        operationsWithProvenanceCount: 0,
      };
    }

    const reportFindings = report?.findings ?? [];
    const findingsById = new Map(reportFindings.map((f) => [f.id, f]));
    const linkedFindings =
      reportFindings.length > 0
        ? reportFindings.filter((f) => draft.selectedFindingIds.includes(f.id))
        : [];
    const linkedFindingIds =
      reportFindings.length > 0
        ? linkedFindings.map((f) => f.id)
        : draft.selectedFindingIds;
    const linkedFindingSet = new Set(linkedFindingIds);

    const linkedEvidenceItems = (report?.evidence ?? []).filter(
      (ev) =>
        draft.selectedEvidenceIds.includes(ev.id) &&
        compatibleEvidenceMap.get(ev.id)?.compatible !== false,
    );
    const linkedEvidenceIds = linkedEvidenceItems.map((ev) => ev.id);
    const allowedEvidenceRefs = new Set(
      linkedEvidenceItems.map((ev) => ev.evidence_ref.toUpperCase()),
    );

    const operations = draft.fileOperations.map((op) => {
      const validFindingRef =
        op.findingRef && linkedFindingSet.has(op.findingRef) ? op.findingRef : null;
      const validEvidenceRefs = Array.from(
        new Set(
          op.evidenceRefs
            .map((ref) => ref.toUpperCase())
            .filter((ref) => allowedEvidenceRefs.has(ref)),
        ),
      ).sort();
      return {
        id: op.id,
        path: op.path.trim(),
        operationType: op.operationType,
        findingRef: validFindingRef,
        findingTitle: validFindingRef ? (findingsById.get(validFindingRef)?.title ?? null) : null,
        evidenceRefs: validEvidenceRefs,
        hasProvenance: Boolean(validFindingRef) || validEvidenceRefs.length > 0,
      };
    });

    return {
      isLinked: true,
      linkedFindings,
      linkedFindingIds,
      linkedEvidenceItems,
      linkedEvidenceIds,
      allowedEvidenceRefs,
      operations,
      operationsWithProvenanceCount: operations.filter((op) => op.hasProvenance).length,
    };
  }, [
    sourceInvestigationId,
    invInaccessible,
    invStatusIneligible,
    report,
    draft.selectedFindingIds,
    draft.selectedEvidenceIds,
    draft.fileOperations,
    compatibleEvidenceMap,
  ]);

  const createMutation = useCreateAndMaybeSubmitProposal(orgId);

  const resetForm = () => {
    setTitle("");
    setDescription("");
    setPrTitle("");
    setPrBody("");
    setSourceInvestigationId("");
    setPinnedInvestigationSnapshotId(null);
    setMultiRepoNotice(null);
    setContextWarning(null);
    setFormError(null);
    dispatch({
      type: "RESET",
      actionType: "CREATE_FILE",
      initialFindingId: undefined,
      initialFilePath: "",
    });
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setFormError(null);

    if (!projectId || !repositoryId) {
      setFormError("Select a project and connected repository.");
      return;
    }
    if (invInaccessible || invStatusIneligible) {
      setFormError(
        "Resolve the selected source investigation issue or switch to a standalone proposal.",
      );
      return;
    }
    if (!snapshotId || !selectedSnapshot) {
      setFormError(
        "A verified complete repository snapshot is required to anchor a proposal.",
      );
      return;
    }
    if (!selectedSnapshotEval.eligible) {
      setFormError(
        selectedSnapshotEval.reason ??
          "Selected snapshot is not eligible as a baseline for this branch.",
      );
      return;
    }

    const fileOperationsPayload: ProposedFileOperation[] = draft.fileOperations.map((op, index) => {
      const validatedOp = validatedProvenance.operations[index];
      const hasOpProvenance =
        validatedProvenance.isLinked &&
        validatedOp &&
        (validatedOp.findingRef !== null || validatedOp.evidenceRefs.length > 0);
      return {
        path: op.path.trim(),
        operation_type: op.operationType,
        expected_blob_sha:
          op.operationType === "CREATE_FILE" ? null : op.expectedBlobSha.trim() || null,
        proposed_content: op.operationType === "DELETE_FILE" ? null : op.proposedContent || null,
        unified_diff: op.unifiedDiff.trim() || null,
        ...(hasOpProvenance
          ? {
              source_metadata: {
                summary: null,
                language: null,
                finding_ref: validatedOp.findingRef,
                evidence_refs: validatedOp.evidenceRefs,
              },
            }
          : {}),
      };
    });

    try {
      const created = await createMutation.mutateAsync({
        projectId,
        autoSubmit,
        payload: {
          repository_id: repositoryId,
          source_investigation_id: validatedProvenance.isLinked ? sourceInvestigationId : null,
          source_snapshot_id: snapshotId,
          action_type: draft.actionType,
          title: title.trim(),
          description: description.trim(),
          target_branch: targetBranch.trim(),
          base_commit_sha: baseCommitSha.trim(),
          finding_ids: validatedProvenance.isLinked ? validatedProvenance.linkedFindingIds : [],
          evidence_ids: validatedProvenance.isLinked ? validatedProvenance.linkedEvidenceIds : [],
          file_operations: fileOperationsPayload,
          pull_request:
            draft.actionType === "CREATE_PULL_REQUEST"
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

  const isLinkedInvestigation = Boolean(sourceInvestigationId);
  const pinnedMismatchActive = Boolean(
    pinnedInvestigationSnapshotId &&
      snapshotId === pinnedInvestigationSnapshotId &&
      !selectedSnapshotEval.eligible,
  );

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] max-w-3xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Plus className="h-4 w-4 text-sky-400" aria-hidden="true" />
            New Action Proposal
          </DialogTitle>
          <DialogDescription>
            Create a cryptographically hashed repository modification proposal, optionally anchored to
            verified investigation findings and supporting evidence.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="mt-4 space-y-4">
          {contextWarning && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
              <span>{contextWarning}</span>
            </div>
          )}

          {/* Project & Source Investigation Selector */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
                Project
              </label>
              <select
                aria-label="Proposal project"
                value={projectId}
                onChange={(e) => {
                  const nextProj = e.target.value;
                  setProjectId(nextProj);
                  setRepositoryId("");
                  setSnapshotId("");
                  setBaseCommitSha("");
                  setPinnedInvestigationSnapshotId(null);
                  setSourceInvestigationId("");
                  dispatch({ type: "CLEAR_PROVENANCE" });
                  setMultiRepoNotice(null);
                  setContextWarning(null);
                  hasExplicitRepoRef.current = false;
                  appliedReportKeyRef.current = null;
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
                Source Investigation (Optional)
              </label>
              <select
                aria-label="Source investigation"
                value={sourceInvestigationId}
                onChange={(e) => handleInvestigationChange(e.target.value)}
                className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-sm text-[var(--text-primary)]"
              >
                <option value="">Standalone proposal (no linked investigation)</option>
                {eligibleInvestigations.map((inv) => (
                  <option key={inv.id} value={inv.id}>
                    [{inv.status}] {inv.question.slice(0, 72)}
                  </option>
                ))}
                {sourceInvestigationId &&
                  !eligibleInvestigations.some((inv) => inv.id === sourceInvestigationId) && (
                    <option value={sourceInvestigationId}>
                      Selected investigation ({sourceInvestigationId.slice(0, 8)}...)
                    </option>
                  )}
              </select>
            </div>
          </div>

          {/* Standalone vs Investigation-Linked Provenance Mode Indicator */}
          <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                {isLinkedInvestigation ? (
                  <Badge variant="info">
                    <Link2 className="h-3 w-3" aria-hidden="true" />
                    Investigation-Linked Proposal
                  </Badge>
                ) : (
                  <Badge variant="secondary">Standalone Proposal</Badge>
                )}
                {selectedInvestigation && (
                  <InvestigationStatusBadge status={selectedInvestigation.status} />
                )}
                <span className="text-[var(--text-secondary)]">
                  {isLinkedInvestigation
                    ? selectedInvestigation
                      ? selectedInvestigation.question
                      : "Loading investigation details..."
                    : "No source investigation attached; manual repository change only."}
                </span>
              </div>

              {isLinkedInvestigation && report && (
                <button
                  type="button"
                  onClick={() => setProvenanceExpanded((prev) => !prev)}
                  className="inline-flex items-center gap-1 text-[11px] font-medium text-sky-400 hover:underline"
                >
                  {provenanceExpanded ? (
                    <>
                      Hide findings & evidence
                      <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
                    </>
                  ) : (
                    <>
                      Select findings & evidence ({validatedProvenance.linkedFindingIds.length}{" "}
                      findings · {validatedProvenance.linkedEvidenceItems.length} evidence)
                      <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                    </>
                  )}
                </button>
              )}
            </div>

            {invInaccessible && (
              <p className="mt-1.5 text-rose-300" role="alert">
                Selected investigation was not found or is inaccessible in this project. Switch to
                standalone or choose a completed/partial investigation.
              </p>
            )}
            {invStatusIneligible && selectedInvestigation && (
              <p className="mt-1.5 text-amber-300" role="alert">
                Investigation has status &quot;{selectedInvestigation.status}&quot;. Only completed or
                partial investigations can be linked to action proposals.
              </p>
            )}
          </div>

          {/* Repository & Baseline Snapshot */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
                Repository
              </label>
              <select
                aria-label="Proposal repository"
                value={repositoryId}
                onChange={(e) => handleRepositoryChange(e.target.value)}
                className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-sm text-[var(--text-primary)]"
              >
                {repositories.length === 0 ? (
                  <option value="">No linked repositories</option>
                ) : (
                  <>
                    {!repositoryId && <option value="">Select target repository...</option>}
                    {repositories.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.full_name}
                      </option>
                    ))}
                  </>
                )}
              </select>
            </div>

            <div>
              <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
                Baseline Snapshot
              </label>
              <select
                aria-label="Baseline snapshot"
                value={snapshotId}
                onChange={(e) => handleSnapshotChange(e.target.value)}
                required
                className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 text-sm text-[var(--text-primary)]"
              >
                {allSnapshots.length === 0 ? (
                  <option value="">No snapshots available</option>
                ) : (
                  <>
                    {pinnedInvestigationSnapshotId &&
                      !allSnapshots.some((s) => s.id === pinnedInvestigationSnapshotId) && (
                        <option value={pinnedInvestigationSnapshotId}>
                          Investigation snapshot ({pinnedInvestigationSnapshotId.slice(0, 8)}...) ·
                          Unavailable
                        </option>
                      )}
                    {allSnapshots.map((s) => {
                      const evalInfo = evaluateSnapshot(s);
                      const branchLabel = s.branch_name ?? "unknown";
                      return (
                        <option key={s.id} value={s.id}>
                          {branchLabel} @ {s.commit_sha.slice(0, 8)} · {evalInfo.freshnessLabel} (
                          {s.file_count} files)
                        </option>
                      );
                    })}
                  </>
                )}
              </select>
            </div>
          </div>

          {multiRepoNotice && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-sky-500/30 bg-sky-500/10 px-3 py-2 text-xs text-sky-200"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
              <span>{multiRepoNotice}</span>
            </div>
          )}

          {/* Snapshot Freshness & Investigation Mismatch Banner */}
          <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[var(--text-secondary)]">
                Snapshot Branch:{" "}
                <strong className="font-mono text-[var(--text-primary)]">
                  {selectedSnapshot ? (selectedSnapshot.branch_name ?? "Unknown (Legacy)") : "None"}
                </strong>
                {" · "}
                Commit:{" "}
                <strong className="font-mono text-[var(--text-primary)]">
                  {selectedSnapshot ? selectedSnapshot.commit_sha.slice(0, 10) : "—"}
                </strong>
              </span>
              <span
                className={
                  selectedSnapshotEval.eligible
                    ? "font-medium text-emerald-300"
                    : "font-medium text-amber-300"
                }
              >
                {selectedSnapshotEval.freshnessLabel} ·{" "}
                {selectedSnapshotEval.eligible ? "Eligible baseline" : "Ineligible"}
              </span>
            </div>
            {!selectedSnapshotEval.eligible && selectedSnapshotEval.reason && (
              <div className="mt-1.5 space-y-2 text-amber-200" role="alert">
                <p>
                  {pinnedMismatchActive
                    ? `Investigation baseline mismatch: ${selectedSnapshotEval.reason}`
                    : selectedSnapshotEval.reason}
                </p>
                {pinnedMismatchActive && latestEligibleSnapshot && !syncInProgress && (
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    onClick={() => handleSnapshotChange(latestEligibleSnapshot.id)}
                  >
                    Resolve: Switch to latest eligible snapshot (
                    {latestEligibleSnapshot.commit_sha.slice(0, 8)})
                  </Button>
                )}
              </div>
            )}
          </div>

          {/* Progressive Investigation Findings & Evidence Picker (Global Proposal Provenance) */}
          {isLinkedInvestigation && !invInaccessible && !invStatusIneligible && provenanceExpanded && (
            <div className="space-y-3 rounded-md border border-sky-500/25 bg-[var(--bg-canvas)] p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="flex items-center gap-1.5 text-xs font-semibold text-[var(--text-primary)]">
                  <FileSearch className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                  Investigation Findings & Supporting Evidence (Proposal Scope)
                </p>
                {report && (
                  <span className="text-[11px] text-[var(--text-muted)]">
                    {validatedProvenance.linkedFindingIds.length} finding(s) ·{" "}
                    {validatedProvenance.linkedEvidenceItems.length} evidence item(s) selected
                  </span>
                )}
              </div>

              {reportQuery.isLoading ? (
                <div className="flex items-center gap-2 py-2 text-xs text-[var(--text-muted)]">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                  Loading investigation findings and evidence...
                </div>
              ) : reportQuery.isError ? (
                <p className="text-xs text-rose-300">{reportQuery.error.message}</p>
              ) : report ? (
                <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                  {/* Findings */}
                  <div className="space-y-1.5">
                    <p className="text-[11px] font-medium uppercase tracking-wide text-[var(--text-muted)]">
                      Findings ({report.findings.length})
                    </p>
                    {report.findings.length === 0 ? (
                      <p className="text-xs text-[var(--text-muted)]">
                        No findings recorded on this investigation.
                      </p>
                    ) : (
                      <div className="max-h-44 space-y-1.5 overflow-y-auto pr-1">
                        {report.findings.map((finding) => {
                          const checked = draft.selectedFindingIds.includes(finding.id);
                          return (
                            <label
                              key={finding.id}
                              className={cn(
                                "flex cursor-pointer items-start gap-2 rounded border p-2 text-xs transition-colors",
                                checked
                                  ? "border-sky-500/40 bg-sky-500/10"
                                  : "border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:border-[var(--border-strong)]",
                              )}
                            >
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() =>
                                  dispatch({ type: "TOGGLE_FINDING", findingId: finding.id })
                                }
                                className="mt-0.5"
                              />
                              <div className="min-w-0 flex-1 space-y-1">
                                <div className="flex flex-wrap items-center gap-1">
                                  <SupportStatusBadge status={finding.support_status} />
                                  <span className="text-[10px] text-[var(--text-muted)]">
                                    {finding.finding_type.replace(/_/g, " ")}
                                  </span>
                                </div>
                                <p className="font-medium text-[var(--text-primary)]">
                                  {finding.title}
                                </p>
                              </div>
                            </label>
                          );
                        })}
                      </div>
                    )}
                  </div>

                  {/* Evidence */}
                  <div className="space-y-1.5">
                    <p className="text-[11px] font-medium uppercase tracking-wide text-[var(--text-muted)]">
                      Supporting Evidence ({report.evidence.length})
                    </p>
                    {report.evidence.length === 0 ? (
                      <p className="text-xs text-[var(--text-muted)]">
                        No catalogued evidence items available.
                      </p>
                    ) : (
                      <div className="max-h-44 space-y-1.5 overflow-y-auto pr-1">
                        {report.evidence.map((ev) => {
                          const compat = compatibleEvidenceMap.get(ev.id) ?? {
                            compatible: true,
                            reason: null,
                          };
                          const checked =
                            compat.compatible && draft.selectedEvidenceIds.includes(ev.id);
                          return (
                            <label
                              key={ev.id}
                              className={cn(
                                "flex items-start gap-2 rounded border p-2 text-xs transition-colors",
                                !compat.compatible
                                  ? "cursor-not-allowed border-[var(--border-subtle)] bg-[var(--bg-surface)] opacity-55"
                                  : checked
                                    ? "cursor-pointer border-sky-500/40 bg-sky-500/10"
                                    : "cursor-pointer border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:border-[var(--border-strong)]",
                              )}
                            >
                              <input
                                type="checkbox"
                                checked={checked}
                                disabled={!compat.compatible}
                                onChange={() => {
                                  if (compat.compatible) {
                                    dispatch({ type: "TOGGLE_EVIDENCE", evidence: ev });
                                  }
                                }}
                                className="mt-0.5"
                              />
                              <div className="min-w-0 flex-1 space-y-0.5">
                                <div className="flex flex-wrap items-center gap-1.5 font-mono text-[11px]">
                                  <Badge variant="info" className="font-mono">
                                    {ev.evidence_ref}
                                  </Badge>
                                  <span className="truncate text-[var(--text-primary)]">
                                    {ev.file_path}:{ev.start_line}-{ev.end_line}
                                  </span>
                                </div>
                                <div className="flex flex-wrap items-center gap-2 text-[10px] text-[var(--text-muted)]">
                                  <span>
                                    {ev.source_type === "uploaded_doc"
                                      ? "Uploaded document"
                                      : "Repository file"}
                                  </span>
                                  {ev.commit_sha && (
                                    <span className="inline-flex items-center gap-0.5 font-mono">
                                      <GitCommit className="h-2.5 w-2.5" aria-hidden="true" />
                                      {ev.commit_sha.slice(0, 8)}
                                    </span>
                                  )}
                                  {!compat.compatible && compat.reason && (
                                    <span className="text-amber-300">· {compat.reason}</span>
                                  )}
                                </div>
                              </div>
                            </label>
                          );
                        })}
                      </div>
                    )}
                  </div>
                </div>
              ) : null}
            </div>
          )}

          {/* Action Type & Branch / Commit */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div>
              <label className="mb-1 block text-xs font-medium text-[var(--text-secondary)]">
                Action Type
              </label>
              <select
                aria-label="Proposal action type"
                value={draft.actionType}
                onChange={(e) =>
                  dispatch({
                    type: "SET_ACTION_TYPE",
                    actionType: e.target.value as ProposalActionType,
                  })
                }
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
                Target Branch
              </label>
              <Input
                value={targetBranch}
                readOnly
                aria-label="Target branch"
                placeholder="main"
                className="bg-[var(--bg-canvas)] text-[var(--text-secondary)]"
                required
              />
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

          {/* File Operations & Explicit Per-Operation Provenance Assignment */}
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs font-semibold text-[var(--text-primary)]">
                Proposed File Operations ({draft.fileOperations.length})
              </p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={draft.fileOperations.length >= 20}
                onClick={() => dispatch({ type: "ADD_OPERATION" })}
              >
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                Add File Operation
              </Button>
            </div>

            {draft.fileOperations.map((op, opIndex) => {
              const opNeedsBlobSha = op.operationType !== "CREATE_FILE";
              const validatedOp = validatedProvenance.operations[opIndex];
              const opNumber = opIndex + 1;

              return (
                <div
                  key={op.id}
                  data-testid={`file-operation-${opNumber}`}
                  className="space-y-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-[var(--text-primary)]">
                      {draft.fileOperations.length > 1
                        ? `File Operation #${opNumber}`
                        : "Proposed File Operation"}
                    </span>
                    <div className="flex items-center gap-2">
                      {draft.fileOperations.length > 1 && (
                        <>
                          <select
                            aria-label={`Operation ${opNumber} type`}
                            value={op.operationType}
                            onChange={(e) =>
                              dispatch({
                                type: "UPDATE_OPERATION",
                                id: op.id,
                                patch: { operationType: e.target.value as FileOperationType },
                              })
                            }
                            className="h-7 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-[11px] text-[var(--text-primary)]"
                          >
                            <option value="CREATE_FILE">CREATE_FILE</option>
                            <option value="MODIFY_FILE">MODIFY_FILE</option>
                            <option value="DELETE_FILE">DELETE_FILE</option>
                          </select>
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            aria-label={`Remove operation ${opNumber}`}
                            onClick={() => dispatch({ type: "REMOVE_OPERATION", id: op.id })}
                          >
                            <Trash2 className="h-3.5 w-3.5 text-rose-300" aria-hidden="true" />
                          </Button>
                        </>
                      )}
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <div>
                      <label className="mb-1 block text-xs text-[var(--text-secondary)]">
                        Repository-Relative Path
                      </label>
                      <Input
                        value={op.path}
                        aria-label={`Operation ${opNumber} path`}
                        onChange={(e) =>
                          dispatch({
                            type: "UPDATE_OPERATION",
                            id: op.id,
                            patch: { path: e.target.value },
                          })
                        }
                        placeholder="backend/app/core/security.py"
                        className="font-mono text-xs"
                        required
                      />
                    </div>
                    {opNeedsBlobSha && (
                      <div>
                        <label className="mb-1 block text-xs text-[var(--text-secondary)]">
                          Expected Base Blob SHA
                        </label>
                        <Input
                          value={op.expectedBlobSha}
                          aria-label={`Operation ${opNumber} expected blob sha`}
                          onChange={(e) =>
                            dispatch({
                              type: "UPDATE_OPERATION",
                              id: op.id,
                              patch: { expectedBlobSha: e.target.value },
                            })
                          }
                          placeholder="40-char git blob SHA"
                          className="font-mono text-xs"
                          required
                        />
                      </div>
                    )}
                  </div>

                  {isLinkedInvestigation &&
                    !invInaccessible &&
                    !invStatusIneligible &&
                    report &&
                    (validatedProvenance.linkedFindingIds.length > 0 ||
                      validatedProvenance.linkedEvidenceItems.length > 0) && (
                      <div className="space-y-2.5 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <p className="text-[11px] font-semibold text-[var(--text-primary)]">
                            Operation #{opNumber} Provenance Links
                          </p>
                          <Badge variant={validatedOp?.hasProvenance ? "info" : "secondary"}>
                            {validatedOp?.hasProvenance
                              ? `Attached: ${validatedOp.findingRef ? "finding" : ""}${
                                  validatedOp.findingRef && validatedOp.evidenceRefs.length > 0
                                    ? " + "
                                    : ""
                                }${
                                  validatedOp.evidenceRefs.length > 0
                                    ? validatedOp.evidenceRefs.join(", ")
                                    : ""
                                }`
                              : "No operation provenance attached"}
                          </Badge>
                        </div>

                        {validatedProvenance.linkedFindingIds.length > 0 && (
                          <div>
                            <label className="mb-1 block text-[11px] text-[var(--text-muted)]">
                              Primary Finding Attached to Operation #{opNumber}
                            </label>
                            <select
                              aria-label={
                                opNumber === 1
                                  ? "File operation finding reference"
                                  : `File operation ${opNumber} finding reference`
                              }
                              value={validatedOp?.findingRef ?? ""}
                              onChange={(e) =>
                                dispatch({
                                  type: "UPDATE_OPERATION",
                                  id: op.id,
                                  patch: { findingRef: e.target.value },
                                })
                              }
                              className="h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-xs text-[var(--text-primary)]"
                            >
                              <option value="">None attached to this file operation</option>
                              {validatedProvenance.linkedFindings.map((f) => (
                                <option key={f.id} value={f.id}>
                                  {f.title} ({f.support_status})
                                </option>
                              ))}
                            </select>
                          </div>
                        )}

                        {validatedProvenance.linkedEvidenceItems.length > 0 && (
                          <div className="space-y-1.5">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <p className="text-[11px] text-[var(--text-muted)]">
                                Attach Selected Evidence to Operation #{opNumber} (
                                {validatedOp?.evidenceRefs.length ?? 0} attached)
                              </p>
                              <div className="flex items-center gap-2">
                                <button
                                  type="button"
                                  onClick={() =>
                                    dispatch({
                                      type: "ATTACH_ALL_EVIDENCE_TO_OP",
                                      opId: op.id,
                                      evidenceRefs: validatedProvenance.linkedEvidenceItems.map(
                                        (ev) => ev.evidence_ref,
                                      ),
                                    })
                                  }
                                  className="text-[11px] font-medium text-sky-400 hover:underline"
                                >
                                  Attach all selected
                                </button>
                                {(validatedOp?.evidenceRefs.length ?? 0) > 0 && (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      dispatch({ type: "CLEAR_OP_PROVENANCE", opId: op.id })
                                    }
                                    className="text-[11px] text-[var(--text-muted)] hover:underline"
                                  >
                                    Clear
                                  </button>
                                )}
                              </div>
                            </div>
                            <div className="flex flex-wrap gap-1.5">
                              {validatedProvenance.linkedEvidenceItems.map((ev) => {
                                const ref = ev.evidence_ref.toUpperCase();
                                const active =
                                  validatedOp?.evidenceRefs.includes(ref) ?? false;
                                return (
                                  <label
                                    key={ev.id}
                                    className={cn(
                                      "inline-flex cursor-pointer items-center gap-1.5 rounded border px-2 py-1 font-mono text-[11px] transition-colors",
                                      active
                                        ? "border-sky-400 bg-sky-500/20 text-sky-200"
                                        : "border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                                    )}
                                  >
                                    <input
                                      type="checkbox"
                                      checked={active}
                                      aria-label={`Attach ${ref} to operation ${opNumber}`}
                                      onChange={() =>
                                        dispatch({
                                          type: "TOGGLE_OP_EVIDENCE",
                                          opId: op.id,
                                          evidenceRef: ref,
                                          allowedEvidenceRefs:
                                            validatedProvenance.allowedEvidenceRefs,
                                        })
                                      }
                                    />
                                    <span>
                                      {ref} · {ev.file_path}
                                    </span>
                                  </label>
                                );
                              })}
                            </div>
                          </div>
                        )}
                      </div>
                    )}

                  {op.operationType !== "DELETE_FILE" && (
                    <div>
                      <label className="mb-1 block text-xs text-[var(--text-secondary)]">
                        Proposed Content
                      </label>
                      <textarea
                        value={op.proposedContent}
                        aria-label={`Operation ${opNumber} proposed content`}
                        onChange={(e) =>
                          dispatch({
                            type: "UPDATE_OPERATION",
                            id: op.id,
                            patch: { proposedContent: e.target.value },
                          })
                        }
                        rows={4}
                        placeholder="Full normalized UTF-8 file content..."
                        className="w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 font-mono text-xs text-[var(--text-primary)]"
                        required={op.operationType === "CREATE_FILE"}
                      />
                    </div>
                  )}
                  <div>
                    <label className="mb-1 block text-xs text-[var(--text-secondary)]">
                      Unified Diff (Optional)
                    </label>
                    <textarea
                      value={op.unifiedDiff}
                      aria-label={`Operation ${opNumber} unified diff`}
                      onChange={(e) =>
                        dispatch({
                          type: "UPDATE_OPERATION",
                          id: op.id,
                          patch: { unifiedDiff: e.target.value },
                        })
                      }
                      rows={2}
                      placeholder="--- a/file.py\n+++ b/file.py"
                      className="w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 font-mono text-xs text-[var(--text-primary)]"
                    />
                  </div>
                </div>
              );
            })}
          </div>

          {draft.actionType === "CREATE_PULL_REQUEST" && (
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

          {/* Authoritative Provenance Review Summary before Submit */}
          {validatedProvenance.isLinked && (
            <div
              data-testid="provenance-review-summary"
              className="space-y-2 rounded-md border border-sky-500/25 bg-sky-500/[0.04] px-3 py-2.5 text-xs text-[var(--text-secondary)]"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-[var(--text-primary)]">
                  Provenance Review ({sourceInvestigationId.slice(0, 8)})
                </span>
                <span className="font-mono text-[11px] text-sky-300">
                  {validatedProvenance.linkedFindingIds.length} linked finding
                  {validatedProvenance.linkedFindingIds.length === 1 ? "" : "s"} ·{" "}
                  {validatedProvenance.linkedEvidenceItems.length} linked evidence item
                  {validatedProvenance.linkedEvidenceItems.length === 1 ? "" : "s"} ·{" "}
                  {validatedProvenance.operationsWithProvenanceCount} operation
                  {validatedProvenance.operationsWithProvenanceCount === 1 ? "" : "s"} with
                  provenance references
                </span>
              </div>

              <div className="space-y-1 border-t border-sky-500/20 pt-1.5 text-[11px]">
                {validatedProvenance.operations.map((op, index) => (
                  <div
                    key={op.id}
                    className="flex flex-wrap items-center justify-between gap-2"
                  >
                    <span className="font-mono text-[var(--text-primary)]">
                      Op #{index + 1} ({op.path || "unset path"} · {op.operationType}):
                    </span>
                    <span>
                      Finding:{" "}
                      <strong className="text-[var(--text-primary)]">
                        {op.findingTitle ?? "None"}
                      </strong>
                      {" · "}
                      Evidence:{" "}
                      <strong className="font-mono text-sky-300">
                        {op.evidenceRefs.length > 0 ? op.evidenceRefs.join(", ") : "None"}
                      </strong>
                    </span>
                  </div>
                ))}
              </div>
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
              disabled={
                createMutation.isPending ||
                !repositoryId ||
                !snapshotId ||
                syncInProgress ||
                invInaccessible ||
                invStatusIneligible ||
                !selectedSnapshotEval.eligible
              }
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
