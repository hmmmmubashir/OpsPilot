import { useEffect, useState } from "react";
import {
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  ExternalLink,
  FileCode2,
  FileSearch,
  GitCommit,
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
import { shortSha } from "@/features/ingestion/formatters";
import type { InvestigationEvidenceItem } from "@/types/investigation";
import type { Repository } from "@/types/repository";

interface EvidenceExplorerProps {
  evidence: InvestigationEvidenceItem[];
  repositories: Repository[];
  activeEvidenceRef: string | null;
  onSelectEvidenceRef: (ref: string | null) => void;
}

export function EvidenceExplorer({
  evidence,
  repositories,
  activeEvidenceRef,
  onSelectEvidenceRef,
}: EvidenceExplorerProps) {
  const [expandedRefs, setExpandedRefs] = useState<Set<string>>(() => new Set());
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const repoById = new Map(repositories.map((r) => [r.id, r]));

  useEffect(() => {
    if (!activeEvidenceRef) return;
    setExpandedRefs((prev) => {
      const next = new Set(prev);
      next.add(activeEvidenceRef);
      return next;
    });
  }, [activeEvidenceRef]);

  const toggleExpand = (ref: string) => {
    setExpandedRefs((prev) => {
      const next = new Set(prev);
      if (next.has(ref)) {
        next.delete(ref);
      } else {
        next.add(ref);
      }
      return next;
    });
  };

  const handleCopy = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      setTimeout(() => {
        setCopiedKey((curr) => (curr === key ? null : curr));
      }, 1500);
    } catch {
      // Clipboard unavailable in restricted browser context
    }
  };

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2">
              <FileSearch className="h-4 w-4 text-sky-400" aria-hidden="true" />
              Evidence Catalogue ({evidence.length})
            </CardTitle>
            <CardDescription>
              Authoritative retrieved source code and documentation snippets for this run.
            </CardDescription>
          </div>
          {activeEvidenceRef && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => onSelectEvidenceRef(null)}
            >
              Clear focus
            </Button>
          )}
        </div>
      </CardHeader>

      <CardContent>
        {evidence.length === 0 ? (
          <div className="flex flex-col items-center justify-center rounded-md border border-dashed border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 py-8 text-center">
            <FileSearch className="mb-2 h-5 w-5 text-[var(--text-muted)]" aria-hidden="true" />
            <p className="text-xs font-medium text-[var(--text-secondary)]">
              No catalogued evidence items
            </p>
            <p className="mt-1 text-[11px] text-[var(--text-muted)]">
              Matched repository chunks and uploaded doc passages will appear here once retrieved.
            </p>
          </div>
        ) : (
          <div className="space-y-3">
            {evidence.map((item) => {
              const isExpanded = expandedRefs.has(item.evidence_ref);
              const isFocused = activeEvidenceRef === item.evidence_ref;
              const repo = item.repository_id ? repoById.get(item.repository_id) : undefined;
              const externalUrl =
                repo?.html_url && item.commit_sha && item.source_type === "repo_file"
                  ? `${repo.html_url}/blob/${item.commit_sha}/${item.file_path}#L${item.start_line}-L${item.end_line}`
                  : null;

              return (
                <div
                  key={item.id}
                  data-evidence-ref={item.evidence_ref}
                  className={`rounded-md border transition-colors ${
                    isFocused
                      ? "border-sky-400/60 bg-sky-500/[0.06]"
                      : "border-[var(--border-subtle)] bg-[var(--bg-canvas)]"
                  }`}
                >
                  <div className="space-y-2 p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                        <Badge variant="info" className="font-mono">
                          {item.evidence_ref}
                        </Badge>
                        <span className="truncate font-mono text-xs font-medium text-[var(--text-primary)]">
                          {item.file_path}
                        </span>
                        <Badge variant="secondary" className="font-mono">
                          L{item.start_line}–L{item.end_line}
                        </Badge>
                      </div>

                      <div className="flex items-center gap-1">
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="h-7 px-2 text-[11px]"
                          aria-label={`Copy reference ${item.evidence_ref}`}
                          onClick={() => handleCopy(`ref-${item.evidence_ref}`, item.evidence_ref)}
                        >
                          {copiedKey === `ref-${item.evidence_ref}` ? (
                            <Check className="h-3 w-3 text-emerald-400" aria-hidden="true" />
                          ) : (
                            <Copy className="h-3 w-3" aria-hidden="true" />
                          )}
                          Ref
                        </Button>

                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="h-7 px-2 text-[11px]"
                          aria-label={`Copy path ${item.file_path}`}
                          onClick={() => handleCopy(`path-${item.evidence_ref}`, item.file_path)}
                        >
                          {copiedKey === `path-${item.evidence_ref}` ? (
                            <Check className="h-3 w-3 text-emerald-400" aria-hidden="true" />
                          ) : (
                            <Copy className="h-3 w-3" aria-hidden="true" />
                          )}
                          Path
                        </Button>

                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          className="h-7 px-2 text-[11px]"
                          aria-expanded={isExpanded}
                          onClick={() => toggleExpand(item.evidence_ref)}
                        >
                          {isExpanded ? (
                            <>
                              Hide
                              <ChevronUp className="h-3 w-3" aria-hidden="true" />
                            </>
                          ) : (
                            <>
                              Snippet
                              <ChevronDown className="h-3 w-3" aria-hidden="true" />
                            </>
                          )}
                        </Button>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 text-[11px] text-[var(--text-secondary)]">
                      <span className="inline-flex items-center gap-1">
                        <FileCode2 className="h-3 w-3 text-[var(--text-muted)]" aria-hidden="true" />
                        {item.language || item.source_type}
                      </span>
                      {item.commit_sha && (
                        <span className="inline-flex items-center gap-1 font-mono">
                          <GitCommit className="h-3 w-3 text-[var(--text-muted)]" aria-hidden="true" />
                          {shortSha(item.commit_sha)}
                        </span>
                      )}
                      {item.repository_snapshot_id && (
                        <span className="font-mono text-[var(--text-muted)]">
                          snap:{item.repository_snapshot_id.slice(0, 8)}
                        </span>
                      )}
                      <span className="font-mono text-[var(--text-muted)]">
                        ver:{item.document_version_id.slice(0, 8)}
                      </span>
                      {item.retrieval_lanes.map((lane) => (
                        <Badge key={lane} variant="secondary">
                          {lane}
                        </Badge>
                      ))}
                      {externalUrl && (
                        <a
                          href={externalUrl}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 text-sky-300 hover:underline"
                        >
                          GitHub
                          <ExternalLink className="h-3 w-3" aria-hidden="true" />
                        </a>
                      )}
                    </div>
                  </div>

                  {isExpanded && (
                    <div className="border-t border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
                      <pre className="max-h-64 overflow-auto font-mono text-[11px] leading-relaxed text-[var(--text-primary)] whitespace-pre-wrap">
                        {item.excerpt}
                      </pre>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
