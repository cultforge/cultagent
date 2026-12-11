import { normalizeState } from "../lib/api";
import { cn } from "../lib/cn";
import { DOT, StatusPill, type KitTone } from "./kit";

export function stateTone(state: unknown): KitTone {
  const s = normalizeState(state);
  if (s === "running" || s === "online") return "ok";
  if (s === "starting" || s === "stopping" || s === "installing") return "warn";
  if (s === "crashed" || s === "error") return "bad";
  return "neutral";
}

export function stateLabel(state: unknown): string {
  const s = normalizeState(state);
  if (s === "running" || s === "online") return "Online";
  return s ? s[0].toUpperCase() + s.slice(1) : "Unknown";
}

export function StatusDot({ state }: { state: string }) {
  return <span className={cn("inline-block size-2 shrink-0 rounded-full", DOT[stateTone(state)])} />;
}

export function StatusLabel({ state }: { state: string }) {
  const tone = stateTone(state);
  return <strong className={tone === "ok" ? "text-ok" : tone === "bad" ? "text-bad" : "text-fg"}>{stateLabel(state)}</strong>;
}

export function StatusChip({ state }: { state: string }) {
  return <StatusPill tone={stateTone(state)}>{stateLabel(state)}</StatusPill>;
}
