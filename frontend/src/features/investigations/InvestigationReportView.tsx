import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Code2,
  FileText,
  GitPullRequest,
  HelpCircle,
  Info,
  ShieldAlert,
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
import { SupportStatusBadge } from "@/features/investigations/InvestigationStatusBadge";
import type { InvestigationFinding, InvestigationReportResponse } from "@/types/investigation";

interface InvestigationReportViewProps {
  report: InvestigationReportResponse;
  activeEvidenceRef: string | null;
  onSelectEvidenceRef: (ref: string) => void;
  onProposeFix?: (finding: InvestigationFinding) => void;
}

function FindingCard({
  finding,
  activeEvidenceRef,
  onSelectEvidenceRef,
  onProposeFix,
}: {
  finding: InvestigationFinding;
  activeEvidenceRef: string | null;
  onSelectEvidenceRef: (ref: string) => void;
  onProposeFix?: (finding: InvestigationFinding) => void;
}) {
  const isVerified = finding.support_status === "supported";
  const isActionable =
    finding.support_status === "supported" || finding.support_status === "partially_supported";
  const isRejected =
    finding.support_status === "unsupported" || finding.support_status === "contradicted";

  const borderStyle = isVerified
    ? "border-emerald-500/35 bg-emerald-500/[0.03]"
    : finding.support_status === "contradicted"
      ? "border-rose-500/35 bg-rose-500/[0.03]"
      : finding.support_status === "partially_supported"
        ? "border-amber-500/30 bg-amber-500/[0.02]"
        : "border-[var(--border-subtle)] bg-[var(--bg-canvas)]";

  return (
    <div className={`space-y-3 rounded-lg border p-4 ${borderStyle}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <SupportStatusBadge status={finding.support_status} />
            <Badge variant="secondary">{finding.finding_type.replace(/_/g, " ")}</Badge>
            <Badge variant="secondary">severity: {finding.severity}</Badge>
          </div>
          <h4 className="text-sm font-semibold text-[var(--text-primary)]">{finding.title}</h4>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-xs text-[var(--text-secondary)]">
            Confidence {Math.round(finding.confidence_score * 100)}%
          </span>
          {onProposeFix && isActionable && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => onProposeFix(finding)}
            >
              <GitPullRequest className="h-3.5 w-3.5" aria-hidden="true" />
              Propose Fix
            </Button>
          )}
        </div>
      </div>

      <p className="text-xs leading-relaxed text-[var(--text-primary)]">{finding.statement}</p>

      {finding.observed_facts.length > 0 && (
        <div className="space-y-1">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-emerald-300">
            Observed Facts
          </p>
          <ul className="list-disc space-y-1 pl-4 text-xs text-[var(--text-secondary)]">
            {finding.observed_facts.map((fact, idx) => (
              <li key={idx}>{fact}</li>
            ))}
          </ul>
        </div>
      )}

      {finding.inferred_explanations.length > 0 && (
        <div className="space-y-1">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-amber-300">
            Inferred Explanations
          </p>
          <ul className="list-disc space-y-1 pl-4 text-xs text-[var(--text-secondary)]">
            {finding.inferred_explanations.map((inf, idx) => (
              <li key={idx}>{inf}</li>
            ))}
          </ul>
        </div>
      )}

      {finding.citations.length > 0 && (
        <div className="space-y-1.5">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--text-muted)]">
            Supporting Citations
          </p>
          <div className="flex flex-wrap gap-1.5">
            {finding.citations.map((cite) => {
              const selected = activeEvidenceRef === cite.evidence_ref;
              return (
                <button
                  key={`${cite.evidence_ref}-${cite.chunk_id}`}
                  type="button"
                  onClick={() => onSelectEvidenceRef(cite.evidence_ref)}
                  className={`inline-flex items-center gap-1.5 rounded border px-2 py-1 font-mono text-[11px] transition-colors ${
                    selected
                      ? "border-sky-400 bg-sky-500/20 text-sky-200"
                      : "border-[var(--border-subtle)] bg-[var(--bg-surface-elevated)] text-[var(--text-primary)] hover:border-sky-500/50"
                  }`}
                >
                  <span className="font-semibold text-sky-300">{cite.evidence_ref}</span>
                  <span>
                    {cite.file_path}:{cite.start_line}-{cite.end_line}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {isRejected && finding.citations.length === 0 && (
        <p className="text-[11px] text-[var(--text-muted)]">
          No verified citations support this claim; excluded from verified conclusions.
        </p>
      )}

      {finding.verification_notes && (
        <p className="border-t border-[var(--border-subtle)] pt-2 text-[11px] text-[var(--text-secondary)]">
          <span className="font-medium text-[var(--text-primary)]">Verification Note: </span>
          {finding.verification_notes}
        </p>
      )}
    </div>
  );
}

export function InvestigationReportView({
  report,
  activeEvidenceRef,
  onSelectEvidenceRef,
  onProposeFix,
}: InvestigationReportViewProps) {
  const [showMarkdown, setShowMarkdown] = useState(false);

  const supportedFindings = report.findings.filter((f) => f.support_status === "supported");
  const partialFindings = report.findings.filter(
    (f) => f.support_status === "partially_supported",
  );
  const rejectedFindings = report.findings.filter(
    (f) => f.support_status === "unsupported" || f.support_status === "contradicted",
  );

  return (
    <div className="space-y-6">
      {/* Executive Summary */}
      <Card>
        <CardHeader className="gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div>
            <CardTitle className="flex items-center gap-2">
              <FileText className="h-4 w-4 text-emerald-400" aria-hidden="true" />
              Investigation Summary
            </CardTitle>
            <CardDescription>
              Canonical report synthesized strictly from deterministically validated citations.
            </CardDescription>
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setShowMarkdown((prev) => !prev)}
          >
            <Code2 className="h-3.5 w-3.5" aria-hidden="true" />
            {showMarkdown ? "Structured View" : "Raw Canonical Markdown"}
          </Button>
        </CardHeader>
        <CardContent className="space-y-4">
          {showMarkdown ? (
            <pre className="max-h-[480px] overflow-auto rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-4 font-mono text-xs leading-relaxed text-[var(--text-primary)] whitespace-pre-wrap">
              {report.final_report_md}
            </pre>
          ) : (
            <>
              <p className="text-sm leading-relaxed text-[var(--text-primary)]">
                {report.executive_summary}
              </p>
              {report.reasoning_summary && (
                <div className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-xs text-[var(--text-secondary)]">
                  <span className="font-medium text-[var(--text-primary)]">
                    Synthesis Scope:{" "}
                  </span>
                  {report.reasoning_summary}
                </div>
              )}
              {report.plan?.search_queries && report.plan.search_queries.length > 0 && (
                <div className="space-y-1.5">
                  <p className="text-[11px] font-medium uppercase tracking-wide text-[var(--text-muted)]">
                    Executed Search Plan
                  </p>
                  <div className="flex flex-wrap gap-1.5">
                    {report.plan.search_queries.map((q, idx) => (
                      <Badge key={idx} variant="secondary">
                        {q.query}
                      </Badge>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </CardContent>
      </Card>

      {!showMarkdown && (
        <>
          {/* Verified Findings */}
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <CheckCircle2 className="h-4 w-4 text-emerald-400" aria-hidden="true" />
                Verified Findings ({supportedFindings.length})
              </CardTitle>
              <CardDescription>
                Claims directly corroborated by retrieved evidence and validated citations.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              {supportedFindings.length === 0 ? (
                <div className="flex items-center gap-2 rounded-md border border-dashed border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-4 text-xs text-[var(--text-secondary)]">
                  <Info className="h-4 w-4 shrink-0 text-[var(--text-muted)]" aria-hidden="true" />
                  <span>
                    No findings met full SUPPORTED verification thresholds for this investigation.
                  </span>
                </div>
              ) : (
                supportedFindings.map((finding) => (
                  <FindingCard
                    key={finding.id}
                    finding={finding}
                    activeEvidenceRef={activeEvidenceRef}
                    onSelectEvidenceRef={onSelectEvidenceRef}
                    onProposeFix={onProposeFix}
                  />
                ))
              )}
            </CardContent>
          </Card>

          {/* Hypotheses & Partial Explanations */}
          {partialFindings.length > 0 && (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <AlertTriangle className="h-4 w-4 text-amber-400" aria-hidden="true" />
                  Inferred Explanations & Partially Supported Hypotheses ({partialFindings.length})
                </CardTitle>
                <CardDescription>
                  Candidate explanations backed by partial evidence; requires further confirmation
                  before treating as root cause.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-3">
                {partialFindings.map((finding) => (
                  <FindingCard
                    key={finding.id}
                    finding={finding}
                    activeEvidenceRef={activeEvidenceRef}
                    onSelectEvidenceRef={onSelectEvidenceRef}
                    onProposeFix={onProposeFix}
                  />
                ))}
              </CardContent>
            </Card>
          )}

          {/* Rejected / Contradicted Claims */}
          {rejectedFindings.length > 0 && (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <ShieldAlert className="h-4 w-4 text-rose-400" aria-hidden="true" />
                  Rejected & Contradicted Claims ({rejectedFindings.length})
                </CardTitle>
                <CardDescription>
                  Hypotheses downgraded or refuted by the Evidence Verifier and citation gate.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-3">
                {rejectedFindings.map((finding) => (
                  <FindingCard
                    key={finding.id}
                    finding={finding}
                    activeEvidenceRef={activeEvidenceRef}
                    onSelectEvidenceRef={onSelectEvidenceRef}
                    onProposeFix={onProposeFix}
                  />
                ))}
              </CardContent>
            </Card>
          )}

          {/* Uncertainties & Limitations */}
          {(report.uncertainties.length > 0 || report.warnings.length > 0) && (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <HelpCircle className="h-4 w-4 text-[var(--text-secondary)]" aria-hidden="true" />
                  Uncertainties & Investigation Limitations
                </CardTitle>
                <CardDescription>
                  Contradictions, citation diagnostics, retrieval warnings, and bounded scope notes.
                </CardDescription>
              </CardHeader>
              <CardContent>
                <ul className="list-disc space-y-1.5 pl-4 text-xs text-[var(--text-secondary)]">
                  {Array.from(new Set([...report.uncertainties, ...report.warnings])).map(
                    (note, idx) => (
                      <li key={idx}>{note}</li>
                    ),
                  )}
                </ul>
              </CardContent>
            </Card>
          )}
        </>
      )}
    </div>
  );
}
