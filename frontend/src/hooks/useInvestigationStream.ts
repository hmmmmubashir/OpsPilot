import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { investigationKeys } from "@/hooks/useInvestigations";
import { buildInvestigationEventsUrl } from "@/services/investigationService";
import {
  isActiveInvestigationStatus,
  isTerminalInvestigationStatus,
  type InvestigationProgressEvent,
  type InvestigationStatus,
} from "@/types/investigation";

export type StreamConnectionMode = "idle" | "streaming" | "reconnecting" | "polling" | "closed";

const SSE_PROGRESS_EVENTS = [
  "investigation.queued",
  "investigation.started",
  "agent.started",
  "agent.completed",
  "agent.failed",
  "investigation.completed",
  "investigation.partial",
  "investigation.failed",
] as const;

interface UseInvestigationStreamOptions {
  orgId: string | null;
  projectId: string | undefined;
  investigationId: string | undefined;
  status: InvestigationStatus | undefined;
  persistedEvents?: InvestigationProgressEvent[];
}

interface UseInvestigationStreamResult {
  events: InvestigationProgressEvent[];
  connectionMode: StreamConnectionMode;
  usePollingFallback: boolean;
  lastHeartbeatAt: string | null;
}

function mergeEventsMap(
  map: Map<number, InvestigationProgressEvent>,
  incoming: InvestigationProgressEvent[],
): InvestigationProgressEvent[] {
  for (const ev of incoming) {
    map.set(ev.sequence_no, ev);
  }
  return Array.from(map.values()).sort((a, b) => a.sequence_no - b.sequence_no);
}

export function useInvestigationStream({
  orgId,
  projectId,
  investigationId,
  status,
  persistedEvents,
}: UseInvestigationStreamOptions): UseInvestigationStreamResult {
  const queryClient = useQueryClient();
  const eventsMapRef = useRef<Map<number, InvestigationProgressEvent>>(new Map());
  const retryCountRef = useRef(0);

  const [events, setEvents] = useState<InvestigationProgressEvent[]>([]);
  const [connectionMode, setConnectionMode] = useState<StreamConnectionMode>("idle");
  const [lastHeartbeatAt, setLastHeartbeatAt] = useState<string | null>(null);

  const resetStreamBuffer = useCallback(() => {
    eventsMapRef.current = new Map();
    retryCountRef.current = 0;
    setEvents([]);
    setLastHeartbeatAt(null);
  }, []);

  useEffect(() => {
    resetStreamBuffer();
    setConnectionMode("idle");
  }, [orgId, projectId, investigationId, resetStreamBuffer]);

  useEffect(() => {
    if (!persistedEvents) return;
    // Detect clean manual retry reset (sequence count dropped or reset)
    const maxPersisted = persistedEvents.reduce((m, e) => Math.max(m, e.sequence_no), 0);
    const maxBuffered = Array.from(eventsMapRef.current.keys()).reduce(
      (m, k) => Math.max(m, k),
      0,
    );
    if (persistedEvents.length > 0 && maxPersisted < maxBuffered) {
      eventsMapRef.current = new Map();
    }
    setEvents(mergeEventsMap(eventsMapRef.current, persistedEvents));
  }, [persistedEvents]);

  useEffect(() => {
    if (!orgId || !projectId || !investigationId || !status) {
      return;
    }

    if (isTerminalInvestigationStatus(status)) {
      setConnectionMode("closed");
      return;
    }

    if (!isActiveInvestigationStatus(status)) {
      return;
    }

    if (typeof EventSource === "undefined") {
      setConnectionMode("polling");
      return;
    }

    let disposed = false;
    let source: EventSource | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const connect = () => {
      if (disposed) return;

      const latestSeq = Array.from(eventsMapRef.current.keys()).reduce(
        (m, k) => Math.max(m, k),
        0,
      );
      const url = buildInvestigationEventsUrl(orgId, projectId, investigationId, latestSeq);

      source = new EventSource(url, { withCredentials: true });
      setConnectionMode(retryCountRef.current > 0 ? "reconnecting" : "streaming");

      const handleProgressEvent = (raw: MessageEvent) => {
        if (disposed || typeof raw.data !== "string") return;
        try {
          const parsed = JSON.parse(raw.data) as InvestigationProgressEvent;
          setConnectionMode("streaming");
          retryCountRef.current = 0;
          setEvents(mergeEventsMap(eventsMapRef.current, [parsed]));

          const isTerminalEv =
            parsed.event_type === "investigation.completed" ||
            parsed.event_type === "investigation.partial" ||
            parsed.event_type === "investigation.failed";

          queryClient.invalidateQueries({
            queryKey: investigationKeys.detail(orgId, projectId, investigationId),
          });
          queryClient.invalidateQueries({
            queryKey: investigationKeys.steps(orgId, projectId, investigationId),
          });

          if (isTerminalEv) {
            source?.close();
            source = null;
            setConnectionMode("closed");
            queryClient.invalidateQueries({
              queryKey: investigationKeys.report(orgId, projectId, investigationId),
            });
            queryClient.invalidateQueries({
              queryKey: investigationKeys.projectAll(orgId, projectId),
            });
          }
        } catch {
          // Ignore malformed event frame cleanly
        }
      };

      for (const evtName of SSE_PROGRESS_EVENTS) {
        source.addEventListener(evtName, handleProgressEvent as EventListener);
      }

      source.addEventListener("heartbeat", (raw: MessageEvent) => {
        if (disposed) return;
        try {
          const parsed = JSON.parse(String(raw.data)) as { timestamp?: string };
          if (parsed.timestamp) {
            setLastHeartbeatAt(parsed.timestamp);
          }
        } catch {
          setLastHeartbeatAt(new Date().toISOString());
        }
      });

      source.onerror = () => {
        if (disposed) return;
        source?.close();
        source = null;
        retryCountRef.current += 1;

        if (retryCountRef.current > 3) {
          // Gracefully degrade to bounded TanStack Query polling
          setConnectionMode("polling");
          return;
        }

        setConnectionMode("reconnecting");
        const delayMs = Math.min(4000, 750 * retryCountRef.current);
        reconnectTimer = setTimeout(connect, delayMs);
      };
    };

    connect();

    return () => {
      disposed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      source?.close();
    };
  }, [orgId, projectId, investigationId, status, queryClient]);

  const usePollingFallback =
    isActiveInvestigationStatus(status) &&
    (connectionMode === "polling" || connectionMode === "reconnecting");

  return {
    events,
    connectionMode,
    usePollingFallback,
    lastHeartbeatAt,
  };
}
