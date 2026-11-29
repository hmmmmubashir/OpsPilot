import { cn } from "@/lib/utils";

export type StatusTone = "healthy" | "warning" | "error" | "neutral" | "active";

const toneStyles: Record<StatusTone, { dot: string; text: string }> = {
  healthy: { dot: "bg-emerald-400", text: "text-emerald-300" },
  warning: { dot: "bg-amber-400", text: "text-amber-300" },
  error: { dot: "bg-rose-400", text: "text-rose-300" },
  neutral: { dot: "bg-zinc-500", text: "text-[var(--text-secondary)]" },
  active: { dot: "bg-sky-400", text: "text-sky-300" },
};

interface StatusIndicatorProps {
  tone: StatusTone;
  label: string;
  pulse?: boolean;
  className?: string;
}

export function StatusIndicator({
  tone,
  label,
  pulse = false,
  className,
}: StatusIndicatorProps) {
  const styles = toneStyles[tone];
  return (
    <span className={cn("inline-flex items-center gap-2 text-xs font-medium", styles.text, className)}>
      <span className="relative flex h-2 w-2">
        {pulse && (
          <span
            className={cn(
              "absolute inline-flex h-full w-full animate-ping rounded-full opacity-65",
              styles.dot,
            )}
          />
        )}
        <span className={cn("relative inline-flex h-2 w-2 rounded-full", styles.dot)} />
      </span>
      <span>{label}</span>
    </span>
  );
}
