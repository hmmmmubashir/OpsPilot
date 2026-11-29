import * as React from "react";
import { ShieldCheck } from "lucide-react";

import { Badge } from "@/components/ui/badge";

interface AuthLayoutProps {
  children: React.ReactNode;
}

export function AuthLayout({ children }: AuthLayoutProps) {
  return (
    <div className="flex min-h-screen flex-col justify-between bg-[var(--bg-canvas)] px-4 py-8 text-[var(--text-primary)]">
      <div className="mx-auto flex w-full max-w-md flex-1 flex-col justify-center">
        <div className="mb-6 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-9 w-9 items-center justify-center rounded-md border border-sky-500/30 bg-sky-500/15 font-mono text-xs font-semibold text-sky-400">
              OP
            </span>
            <div>
              <p className="text-sm font-semibold tracking-tight text-[var(--text-primary)]">
                OpsPilot
              </p>
              <p className="text-[11px] text-[var(--text-muted)]">
                Evidence-Driven Investigation Platform
              </p>
            </div>
          </div>
          <Badge variant="secondary" className="font-mono text-[10px]">
            Local Auth
          </Badge>
        </div>

        {children}
      </div>

      <footer className="mx-auto mt-8 flex w-full max-w-md items-center justify-center gap-2 text-[11px] text-[var(--text-muted)]">
        <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
        <span>Protected by HttpOnly cookies, rotating sessions &amp; CSRF validation</span>
      </footer>
    </div>
  );
}
