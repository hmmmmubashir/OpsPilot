import { AlertTriangle, Loader2, RefreshCw } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  formatInvestigationApiError,
  formatInvestigationFailure,
} from "@/features/investigations/formatters";
import type { Investigation } from "@/types/investigation";

interface FailureRetryBannerProps {
  investigation: Investigation;
  canRetry: boolean;
  isRetrying: boolean;
  retryError: unknown;
  onRetry: () => void;
}

export function FailureRetryBanner({
  investigation,
  canRetry,
  isRetrying,
  retryError,
  onRetry,
}: FailureRetryBannerProps) {
  if (investigation.status !== "failed" && investigation.status !== "partial") {
    return null;
  }

  const isFailed = investigation.status === "failed";
  const failureInfo = formatInvestigationFailure(
    investigation.error_code,
    investigation.error_message,
  );

  if (!isFailed && !investigation.error_code) {
    return null;
  }

  return (
    <Card className={isFailed ? "border-rose-500/40 bg-rose-500/5" : "border-amber-500/40 bg-amber-500/5"}>
      <CardContent className="flex flex-col gap-4 p-5 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex items-start gap-3">
          <AlertTriangle
            className={`mt-0.5 h-5 w-5 shrink-0 ${isFailed ? "text-rose-400" : "text-amber-400"}`}
            aria-hidden="true"
          />
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-sm font-semibold text-[var(--text-primary)]">
                {failureInfo.title}
              </p>
              {investigation.error_code && (
                <span className="rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-secondary)]">
                  {investigation.error_code}
                </span>
              )}
            </div>
            <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
              {failureInfo.detail}
            </p>
            {retryError ? (
              <p role="alert" className="pt-1 text-xs text-rose-300">
                {formatInvestigationApiError(retryError, "Unable to queue retry.")}
              </p>
            ) : null}
          </div>
        </div>

        {investigation.retryable && canRetry && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={isRetrying}
            onClick={onRetry}
            className="shrink-0"
          >
            {isRetrying ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                Retrying...
              </>
            ) : (
              <>
                <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                Retry Investigation
              </>
            )}
          </Button>
        )}
      </CardContent>
    </Card>
  );
}
