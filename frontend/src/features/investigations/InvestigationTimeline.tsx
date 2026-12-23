import { useState } from "react";
import {
  Activity,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  CircleDashed,
  Clock,
  Loader2,
  Radio,
  XCircle,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { StatusIndicator, type StatusTone } from "@/components/ui/status-indicator";
import { formatDateTime } from "@/features/ingestion/formatters";
import { formatDurationMs, INVESTIGATION_STAGES } from "@/features/investigations/formatters";
import type { StreamConnectionMode } from "@/hooks/useInvestigationStream";
import type {
  AgentStageName,
  InvestigationAgentStep,
  InvestigationProgressEvent,
  InvestigationStatus,
} from "@/types/investigation";

interface InvestigationTimelineProps {
  investigationStatus: InvestigationStatus;
  steps: InvestigationAgentStep[];
  events: InvestigationProgressEvent[];
  connectionMode: StreamConnectionMode;
}

type StageVisualState = "pending" | "active" | "completed" | "failed";

interface ComputedStageInfo {
  key: AgentStageName;
  label: string;
  description: string;
  visualState: StageVisualState;
  latestMessage: string;
  iterationNumber: number;
  durationMs: number | null;
  toolCallsCount: number;
  timestamp: string | null;
}

function getStreamBadge(
  mode: StreamConnectionMode,
  status: InvestigationStatus,
): { tone: StatusTone; label: string; pulse: boolean } {
  if (status === "completed") {
    return { tone: "healthy", label: "Completed", pulse: false };
  }
  if (status === "partial") {
    return { tone: "warning", label: "Completed (Partial)", pulse: false };
  }
  if (status === "failed" || status === "cancelled") {
    return { tone: "error", label: "Stopped", pulse: false };
  }
  if (mode === "streaming") {
    return { tone: "active", label: "Live SSE stream", pulse: true };
  }
  if (mode === "reconnecting") {
    return { tone: "warning", label: "Reconnecting stream...", pulse: true };
  }
  if (mode === "polling") {
    return { tone: "warning", label: "Live polling fallback", pulse: true };
  }
  return { tone: "neutral", label: "Connecting stream...", pulse: false };
}

export function InvestigationTimeline({
  investigationStatus,
  steps,
  events,
  connectionMode,
}: InvestigationTimelineProps) {
  const [showEventLog, setShowEventLog] = useState(false);

  const stageInfos: ComputedStageInfo[] = INVESTIGATION_STAGES.map((stage) => {
    const matchingSteps = steps.filter((s) => s.agent_name === stage.key);
    const matchingEvents = events.filter((e) => e.agent_name === stage.key);

    const latestStep = matchingSteps[matchingSteps.length - 1];
    const latestEvent = matchingEvents[matchingEvents.length - 1];

    let visualState: StageVisualState = "pending";
    if (latestEvent) {
      if (latestEvent.event_type === "agent.failed" || latestEvent.status === "failed") {
        visualState = "failed";
      } else if (latestEvent.event_type === "agent.completed") {
        visualState = "completed";
      } else if (latestEvent.event_type === "agent.started") {
        visualState =
          investigationStatus === "failed" ? "failed" : "active";
      }
    } else if (latestStep) {
      if (latestStep.status === "failed") {
        visualState = "failed";
      } else {
        visualState = "completed";
      }
    }

    const totalDuration =
      matchingSteps.length > 0
        ? matchingSteps.reduce((acc, s) => acc + s.duration_ms, 0)
        : typeof latestEvent?.metadata?.duration_ms === "number"
          ? latestEvent.metadata.duration_ms
          : null;

    const totalTools =
      matchingSteps.length > 0
        ? matchingSteps.reduce((acc, s) => acc + s.tool_calls_count, 0)
        : typeof latestEvent?.metadata?.tool_calls_count === "number"
          ? latestEvent.metadata.tool_calls_count
          : 0;

    return {
      key: stage.key,
      label: stage.label,
      description: stage.description,
      visualState,
      latestMessage: latestStep?.summary || latestEvent?.message || stage.description,
      iterationNumber: latestStep?.iteration_number ?? latestEvent?.iteration_number ?? 0,
      durationMs: totalDuration,
      toolCallsCount: totalTools,
      timestamp: latestEvent?.created_at ?? latestStep?.created_at ?? null,
    };
  });

  const streamStatus = getStreamBadge(connectionMode, investigationStatus);

  return (
    <Card>
      <CardHeader className="gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <CardTitle className="flex items-center gap-2">
            <Activity className="h-4 w-4 text-sky-400" aria-hidden="true" />
            Investigation Progress Timeline
          </CardTitle>
          <CardDescription>
            Deterministic 6-stage LangGraph progression with allowlisted execution telemetry.
          </CardDescription>
        </div>

        <StatusIndicator
          tone={streamStatus.tone}
          label={streamStatus.label}
          pulse={streamStatus.pulse}
        />
      </CardHeader>

      <CardContent className="space-y-4">
        <ol className="space-y-3" aria-label="Agent workflow stages">
          {stageInfos.map((stage, idx) => {
            const borderClass =
              stage.visualState === "active"
                ? "border-sky-500/40 bg-sky-500/5"
                : stage.visualState === "completed"
                  ? "border-emerald-500/25 bg-[var(--bg-canvas)]"
                  : stage.visualState === "failed"
                    ? "border-rose-500/40 bg-rose-500/5"
                    : "border-[var(--border-subtle)] bg-[var(--bg-canvas)] opacity-75";

            return (
              <li
                key={stage.key}
                data-stage={stage.key}
                data-stage-state={stage.visualState}
                className={`rounded-md border p-3 transition-colors ${borderClass}`}
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="flex items-start gap-2.5">
                    <div className="mt-0.5 shrink-0">
                      {stage.visualState === "completed" ? (
                        <CheckCircle2 className="h-4 w-4 text-emerald-400" aria-hidden="true" />
                      ) : stage.visualState === "active" ? (
                        <Loader2
                          className="h-4 w-4 animate-spin text-sky-400"
                          aria-hidden="true"
                        />
                      ) : stage.visualState === "failed" ? (
                        <XCircle className="h-4 w-4 text-rose-400" aria-hidden="true" />
                      ) : (
                        <CircleDashed
                          className="h-4 w-4 text-[var(--text-muted)]"
                          aria-hidden="true"
                        />
                      )}
                    </div>
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-[11px] text-[var(--text-muted)]">
                          0{idx + 1}
                        </span>
                        <span className="text-xs font-semibold text-[var(--text-primary)]">
                          {stage.label}
                        </span>
                        {stage.iterationNumber > 1 && (
                          <Badge variant="info">Pass {stage.iterationNumber}</Badge>
                        )}
                        <Badge
                          variant={
                            stage.visualState === "completed"
                              ? "success"
                              : stage.visualState === "active"
                                ? "info"
                                : stage.visualState === "failed"
                                  ? "danger"
                                  : "secondary"
                          }
                        >
                          {stage.visualState}
                        </Badge>
                      </div>
                      <p className="text-xs text-[var(--text-secondary)]">{stage.latestMessage}</p>
                    </div>
                  </div>

                  <div className="flex shrink-0 flex-col items-end gap-1 text-[11px] text-[var(--text-muted)]">
                    {stage.durationMs !== null && (
                      <span className="inline-flex items-center gap-1 font-mono">
                        <Clock className="h-3 w-3" aria-hidden="true" />
                        {formatDurationMs(stage.durationMs)}
                      </span>
                    )}
                    {stage.toolCallsCount > 0 && (
                      <span>{stage.toolCallsCount} retrieval call(s)</span>
                    )}
                    {stage.timestamp && <span>{formatDateTime(stage.timestamp)}</span>}
                  </div>
                </div>
              </li>
            );
          })}
        </ol>

        {events.length > 0 && (
          <div className="border-t border-[var(--border-subtle)] pt-3">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => setShowEventLog((prev) => !prev)}
              className="h-7 px-2 text-xs text-[var(--text-secondary)]"
            >
              <Radio className="h-3.5 w-3.5" aria-hidden="true" />
              Lifecycle Events ({events.length})
              {showEventLog ? (
                <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
              ) : (
                <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
              )}
            </Button>

            {showEventLog && (
              <ul className="mt-2 max-h-56 space-y-1.5 overflow-y-auto rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5 font-mono text-[11px]">
                {events.map((ev) => (
                  <li key={ev.sequence_no} className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <span className="text-[var(--text-muted)]">#{ev.sequence_no} </span>
                      <span className="text-sky-300">{ev.event_type}</span>
                      <span className="text-[var(--text-secondary)]"> — {ev.message}</span>
                    </div>
                    <span className="shrink-0 text-[var(--text-muted)]">
                      {formatDateTime(ev.created_at)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
