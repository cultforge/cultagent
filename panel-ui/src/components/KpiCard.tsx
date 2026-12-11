import type { ReactNode } from "react";
import { cn } from "../lib/cn";
import { Meter, TEXT, type KitTone } from "./kit";

type Tone = "default" | "ok" | "warn" | "danger";
const KIT: Record<Tone, KitTone> = { default: "neutral", ok: "ok", warn: "warn", danger: "bad" };

/** One number with a label, optional sub line and usage bar. */
export function KpiCard({ label, value, hint, percent, tone = "default", icon }: { label: string; value: ReactNode; hint?: ReactNode; percent?: number | null; tone?: Tone; icon?: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-line bg-ink-1 px-4 py-3">
      <div className="flex items-center justify-between gap-2">
        <div className="truncate text-[11.5px] text-fg-3">{label}</div>
        {icon ? <span className="text-fg-4 [&_svg]:size-3.5">{icon}</span> : null}
      </div>
      <div className={cn("mt-1 truncate text-[20px] font-semibold leading-none tracking-[-0.01em] tabular", tone === "default" || tone === "ok" ? "text-fg" : TEXT[KIT[tone]])}>{value}</div>
      {hint != null && <div className="mt-1.5 truncate text-[11px] text-fg-3">{hint}</div>}
      {percent != null && (
        <div className="mt-3">
          <Meter value={percent} />
        </div>
      )}
    </div>
  );
}

export function metricTone(percent: number | null | undefined): Tone {
  if (percent == null) return "default";
  if (percent >= 90) return "danger";
  if (percent >= 75) return "warn";
  return "ok";
}
