import { ApiClientError } from "@/types/api";
import type { AgentStageName } from "@/types/investigation";

export interface StageDefinition {
  key: AgentStageName;
  label: string;
  description: string;
}

export const INVESTIGATION_STAGES: readonly StageDefinition[] = [
  {
    key: "request_validator",
    label: "Request Validation",
    description: "Sanitizes the question and locks immutable tenant, project, and snapshot scope.",
  },
  {
    key: "planner",
    label: "Investigation Planning",
    description: "Breaks the question into focused search queries without assuming unverified facts.",
  },
  {
    key: "researcher",
    label: "Evidence Research",
    description: "Runs hybrid dense, lexical, and OSKE structural retrieval into the evidence catalogue.",
  },
  {
    key: "hypothesis_analyst",
    label: "Hypothesis Analysis",
    description: "Correlates retrieved evidence and separates observed facts from inferences.",
  },
  {
    key: "evidence_verifier",
    label: "Evidence Verification",
    description: "Challenges claims against citations and requests follow-up evidence if gaps remain.",
  },
  {
    key: "report_composer",
    label: "Report Composition",
    description: "Orders verified findings first and renders canonical evidence-backed output.",
  },
] as const;

export function formatDurationMs(
  durationMs: number | null | undefined,
  startedAt?: string | null,
  completedAt?: string | null,
): string {
  let ms = durationMs;
  if ((ms === null || ms === undefined) && startedAt && completedAt) {
    const start = new Date(startedAt).getTime();
    const end = new Date(completedAt).getTime();
    if (!Number.isNaN(start) && !Number.isNaN(end) && end >= start) {
      ms = end - start;
    }
  }
  if (ms === null || ms === undefined || Number.isNaN(ms) || ms < 0) {
    return "—";
  }
  if (ms < 1000) {
    return `${Math.round(ms)} ms`;
  }
  const seconds = ms / 1000;
  if (seconds < 60) {
    return `${seconds.toFixed(1)} s`;
  }
  const mins = Math.floor(seconds / 60);
  const remSec = Math.round(seconds % 60);
  return `${mins}m ${remSec}s`;
}

export function formatStageLabel(stage: string | null | undefined): string {
  if (!stage) return "Queued";
  const found = INVESTIGATION_STAGES.find((s) => s.key === stage);
  return found ? found.label : stage.replace(/_/g, " ");
}

export function formatInvestigationFailure(
  errorCode: string | null | undefined,
  errorMessage: string | null | undefined,
): { title: string; detail: string } {
  switch (errorCode) {
    case "llm_provider_unavailable":
      return {
        title: "Local LLM provider unavailable",
        detail:
          errorMessage ||
          "Ollama or the configured local model is not currently reachable. No report was fabricated; start Ollama and retry when ready.",
      };
    case "llm_timeout":
    case "investigation_timeout":
    case "task_time_limit_exceeded":
      return {
        title: "Investigation timed out",
        detail:
          errorMessage ||
          "The investigation exceeded its bounded execution timeout. Narrowing the repository or source scope can reduce execution time.",
      };
    case "retrieval_unavailable":
    case "retrieval_error":
      return {
        title: "Evidence retrieval failed",
        detail:
          errorMessage ||
          "All hybrid retrieval lanes failed during evidence collection. Verify PostgreSQL/pgvector and indexing status before retrying.",
      };
    case "snapshot_incomplete":
      return {
        title: "Incomplete repository snapshot",
        detail:
          errorMessage ||
          "The selected repository snapshot is incomplete and cannot be used for grounded investigation.",
      };
    case "llm_output_invalid":
      return {
        title: "Invalid structured agent output",
        detail:
          errorMessage ||
          "The local model did not return valid schema-compliant output within bounded retries.",
      };
    case "stale_job_recovered":
      return {
        title: "Worker execution interrupted",
        detail:
          errorMessage ||
          "A background worker stopped reporting heartbeats; the investigation has been queued for recovery.",
      };
    default:
      return {
        title: "Investigation failed",
        detail:
          errorMessage ||
          "An error prevented the investigation from completing cleanly. Review scope and retry if eligible.",
      };
  }
}

export function formatInvestigationApiError(
  error: unknown,
  fallback = "Unable to complete investigation request. Please try again.",
): string {
  if (error instanceof ApiClientError) {
    if (error.status === 403) {
      return "You do not have permission to start or retry investigations in this organization.";
    }
    if (error.status === 409) {
      return error.message;
    }
    if (error.status === 429) {
      return "Investigation rate limit reached. Please wait a moment before starting another run.";
    }
    if (error.status >= 500) {
      return error.message || "Backend investigation service error. Please retry shortly.";
    }
    return error.message || fallback;
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}
