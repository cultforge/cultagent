import { Meter, type KitTone } from "./kit";

const MAP: Record<string, KitTone | undefined> = { neon: "accent", ok: "ok", warn: "warn", danger: "bad", auto: undefined };

export function ProgressBar({ percent, tone = "auto", className }: { percent?: number | null; tone?: "neon" | "ok" | "warn" | "danger" | "auto"; className?: string }) {
  return (
    <div className={className}>
      <Meter value={percent} tone={MAP[tone]} />
    </div>
  );
}
