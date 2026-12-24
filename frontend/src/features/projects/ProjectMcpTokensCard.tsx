import { type FormEvent, useEffect, useState } from "react";
import {
  AlertCircle,
  Ban,
  Check,
  Copy,
  KeyRound,
  Loader2,
  Plus,
  RefreshCw,
  ShieldCheck,
  Terminal,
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
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDateTime } from "@/features/ingestion/formatters";
import {
  useCreateProjectMcpToken,
  useProjectMcpTokens,
  useRevokeProjectMcpToken,
} from "@/hooks/useMcpTokens";
import type { MCPReadScope, MCPTokenCreatedResponse } from "@/types/mcpToken";

interface ProjectMcpTokensCardProps {
  orgId: string;
  projectId: string;
}

const SCOPE_OPTIONS: Array<{ value: MCPReadScope; label: string }> = [
  { value: "knowledge:read", label: "Hybrid Search (knowledge:read)" },
  { value: "oske:read", label: "Code Structure & Snapshots (oske:read)" },
  { value: "investigations:read", label: "Investigation Reports (investigations:read)" },
];

export function ProjectMcpTokensCard({ orgId, projectId }: ProjectMcpTokensCardProps) {
  const tokensQuery = useProjectMcpTokens(orgId, projectId);
  const createMutation = useCreateProjectMcpToken(orgId, projectId);
  const revokeMutation = useRevokeProjectMcpToken(orgId, projectId);

  const [name, setName] = useState("");
  const [expiresInDays, setExpiresInDays] = useState<number>(30);
  const [selectedScopes, setSelectedScopes] = useState<MCPReadScope[]>([
    "knowledge:read",
    "oske:read",
    "investigations:read",
  ]);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [revealedToken, setRevealedToken] = useState<MCPTokenCreatedResponse | null>(null);
  const [copiedToken, setCopiedToken] = useState(false);
  const [revokingId, setRevokingId] = useState<string | null>(null);

  useEffect(() => {
    setName("");
    setExpiresInDays(30);
    setSelectedScopes(["knowledge:read", "oske:read", "investigations:read"]);
    setValidationError(null);
    setRevealedToken(null);
    setCopiedToken(false);
    setRevokingId(null);
  }, [orgId, projectId]);

  const toggleScope = (scope: MCPReadScope) => {
    setSelectedScopes((prev) =>
      prev.includes(scope) ? prev.filter((item) => item !== scope) : [...prev, scope],
    );
  };

  async function handleCreate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (createMutation.isPending) return;

    const cleanName = name.trim();
    if (cleanName.length < 2) {
      setValidationError("Token label must be at least 2 characters.");
      return;
    }
    if (selectedScopes.length === 0) {
      setValidationError("Select at least one read-only MCP scope.");
      return;
    }

    setValidationError(null);
    setCopiedToken(false);
    try {
      const created = await createMutation.mutateAsync({
        name: cleanName,
        expires_in_days: expiresInDays,
        scopes: selectedScopes,
      });
      setRevealedToken(created);
      setName("");
    } catch {
      // Displayed via createMutation.error
    }
  }

  async function handleCopySecret() {
    if (!revealedToken) return;
    try {
      await navigator.clipboard.writeText(revealedToken.token);
      setCopiedToken(true);
      setTimeout(() => setCopiedToken(false), 2000);
    } catch {
      // Clipboard unavailable in headless browser context
    }
  }

  async function handleRevoke(tokenId: string) {
    setRevokingId(tokenId);
    try {
      await revokeMutation.mutateAsync(tokenId);
      if (revealedToken?.id === tokenId) {
        setRevealedToken(null);
      }
    } catch {
      // Displayed via revokeMutation.error
    } finally {
      setRevokingId(null);
    }
  }

  const tokens = tokensQuery.data?.items ?? [];

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <CardTitle className="flex items-center gap-2">
              <Terminal className="h-4 w-4 text-sky-400" aria-hidden="true" />
              MCP Access (Read-Only STDIO)
            </CardTitle>
            <CardDescription className="mt-1">
              Create personal read-only Model Context Protocol credentials scoped strictly to this
              project for local clients using <code className="font-mono">python -m app.mcp.server</code>.
            </CardDescription>
          </div>
          <Badge variant="secondary">
            <ShieldCheck className="h-3 w-3 text-emerald-400" aria-hidden="true" />
            Read-only · Single project
          </Badge>
        </div>
      </CardHeader>

      <CardContent className="space-y-5">
        {/* One-time token reveal banner */}
        {revealedToken && (
          <div
            role="status"
            className="space-y-3 rounded-md border border-emerald-500/40 bg-emerald-500/10 p-4"
          >
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <p className="text-xs font-semibold text-emerald-200">
                  MCP credential created: {revealedToken.name}
                </p>
                <p className="mt-0.5 text-[11px] text-emerald-100/80">
                  Copy and store this token now. It is hashed before storage and will never be
                  shown again after you dismiss or leave this page.
                </p>
              </div>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => setRevealedToken(null)}
              >
                Dismiss
              </Button>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <code className="flex-1 overflow-x-auto rounded border border-emerald-500/30 bg-[var(--bg-canvas)] px-3 py-2 font-mono text-xs text-[var(--text-primary)]">
                {revealedToken.token}
              </code>
              <Button type="button" size="sm" variant="outline" onClick={handleCopySecret}>
                {copiedToken ? (
                  <>
                    <Check className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
                    Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                    Copy Token
                  </>
                )}
              </Button>
            </div>

            <p className="font-mono text-[11px] text-[var(--text-secondary)]">
              Launch locally with env var{" "}
              <code>OPSPILOT_MCP_TOKEN</code> set, running{" "}
              <code>python -m app.mcp.server</code>.
            </p>
          </div>
        )}

        {/* Create MCP Token Form */}
        <form
          onSubmit={handleCreate}
          className="space-y-3 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-4"
        >
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="space-y-1.5 sm:col-span-2">
              <label
                htmlFor="mcp-token-name"
                className="text-xs font-medium text-[var(--text-secondary)]"
              >
                Credential Label
              </label>
              <Input
                id="mcp-token-name"
                aria-label="Credential label"
                placeholder="e.g. Cursor Local Workspace"
                maxLength={120}
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  if (validationError) setValidationError(null);
                }}
                disabled={createMutation.isPending}
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="mcp-token-expiry"
                className="text-xs font-medium text-[var(--text-secondary)]"
              >
                Expiration
              </label>
              <select
                id="mcp-token-expiry"
                aria-label="Token expiration"
                value={expiresInDays}
                onChange={(e) => setExpiresInDays(Number(e.target.value))}
                disabled={createMutation.isPending}
                className="flex h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs text-[var(--text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]"
              >
                <option value={7}>7 days</option>
                <option value={30}>30 days</option>
                <option value={90}>90 days</option>
              </select>
            </div>
          </div>

          <div className="space-y-1.5">
            <p className="text-[11px] font-medium text-[var(--text-muted)]">Read-Only Scopes</p>
            <div className="flex flex-wrap gap-3">
              {SCOPE_OPTIONS.map((opt) => (
                <label
                  key={opt.value}
                  className="inline-flex items-center gap-1.5 text-xs text-[var(--text-secondary)]"
                >
                  <input
                    type="checkbox"
                    checked={selectedScopes.includes(opt.value)}
                    onChange={() => toggleScope(opt.value)}
                    disabled={createMutation.isPending}
                    className="h-3.5 w-3.5 rounded border-[var(--border-subtle)] bg-[var(--bg-surface)]"
                  />
                  <span>{opt.label}</span>
                </label>
              ))}
            </div>
          </div>

          {(validationError || createMutation.isError) && (
            <div
              role="alert"
              className="flex items-center gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
            >
              <AlertCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>{validationError || createMutation.error?.message}</span>
            </div>
          )}

          <div className="flex justify-end">
            <Button type="submit" size="sm" disabled={createMutation.isPending}>
              {createMutation.isPending ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                  Creating...
                </>
              ) : (
                <>
                  <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                  Create MCP Token
                </>
              )}
            </Button>
          </div>
        </form>

        {revokeMutation.isError && (
          <div
            role="alert"
            className="flex items-center gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
          >
            <AlertCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{revokeMutation.error.message}</span>
          </div>
        )}

        {/* Existing Personal Token Metadata List */}
        {tokensQuery.isLoading ? (
          <div className="space-y-2" aria-label="Loading MCP credentials">
            <Skeleton className="h-12 w-full rounded-md" />
            <Skeleton className="h-12 w-full rounded-md" />
          </div>
        ) : tokensQuery.isError ? (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">
            <span>Unable to load MCP tokens: {tokensQuery.error.message}</span>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => tokensQuery.refetch()}
            >
              <RefreshCw className="h-3 w-3" aria-hidden="true" />
              Reload
            </Button>
          </div>
        ) : tokens.length === 0 ? (
          <EmptyState
            icon={KeyRound}
            title="No personal MCP tokens"
            description="Create a project-scoped read-only token above to connect a local MCP STDIO client."
          />
        ) : (
          <div className="divide-y divide-[var(--border-subtle)] rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
            {tokens.map((item) => {
              const statusLabel = item.revoked_at
                ? "Revoked"
                : item.is_active
                  ? "Active"
                  : "Expired";
              const badgeVariant = item.revoked_at
                ? "danger"
                : item.is_active
                  ? "success"
                  : "secondary";

              return (
                <div
                  key={item.id}
                  className="flex flex-col gap-3 p-3 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-xs font-semibold text-[var(--text-primary)]">
                        {item.name}
                      </span>
                      <Badge variant={badgeVariant}>{statusLabel}</Badge>
                      <code className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-secondary)]">
                        {item.token_prefix}...
                      </code>
                    </div>
                    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[11px] text-[var(--text-muted)]">
                      <span>Scopes: {item.scopes.join(", ")}</span>
                      <span aria-hidden="true">·</span>
                      <span>Created {formatDateTime(item.created_at)}</span>
                      <span aria-hidden="true">·</span>
                      <span>Expires {formatDateTime(item.expires_at)}</span>
                      {item.last_used_at && (
                        <>
                          <span aria-hidden="true">·</span>
                          <span>Last used {formatDateTime(item.last_used_at)}</span>
                        </>
                      )}
                    </div>
                  </div>

                  {item.is_active && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      aria-label={`Revoke token ${item.name}`}
                      disabled={revokingId === item.id}
                      onClick={() => handleRevoke(item.id)}
                      className="shrink-0 text-rose-300 hover:border-rose-500/40 hover:text-rose-200"
                    >
                      {revokingId === item.id ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                      ) : (
                        <Ban className="h-3.5 w-3.5" aria-hidden="true" />
                      )}
                      Revoke
                    </Button>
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
