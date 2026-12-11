import { memo, useLayoutEffect, useRef, useState } from "react";
import { ArrowDown } from "lucide-react";
import { cn } from "../lib/cn";

export function lineText(line: string | { text?: string }): string {
  if (typeof line === "string") return line;
  return String(line?.text ?? "");
}

type Tone = "default" | "dim" | "info" | "warn" | "error" | "ok" | "chat";

function toneFor(line: string): Tone {
  if (/\b(fatal|severe|error|exception|crash|failed)\b/i.test(line)) return "error";
  if (/\b(warn(ing)?)\b/i.test(line) || /\[.*\/warn\]/i.test(line)) return "warn";
  if (/\b(done|started|ready|success)\b/i.test(line)) return "ok";
  if (/\[.*\/debug\]/i.test(line)) return "dim";
  if (/^<\w+>/.test(line) || /\]: <\w+>/.test(line)) return "chat";
  return "default";
}

const TONE_CLASS: Record<Tone, string> = {
  default: "text-fg-2",
  dim: "text-fg-3",
  info: "text-fg-2",
  warn: "text-warn",
  error: "text-bad",
  ok: "text-ok/90",
  chat: "text-fg",
};

const CHUNK = 200;

/**
 * Lines are rendered in fixed blocks of 200, keyed by absolute line number, so
 * appending only re-renders the last block; off-screen blocks skip layout and
 * paint (content-visibility).
 */
const Block = memo(
  function Block({ lines }: { lines: string[]; from: number; to: number }) {
    return (
      <div style={{ contentVisibility: "auto", containIntrinsicSize: `auto ${lines.length * 20}px` }}>
        {lines.map((text, i) => (
          <div key={i} className={cn("whitespace-pre-wrap break-all [overflow-wrap:anywhere]", TONE_CLASS[toneFor(text)])}>
            {text || " "}
          </div>
        ))}
      </div>
    );
  },
  // Sliding windows (overview polls the last N lines) change content at the same range: compare the ends too.
  (a, b) => a.from === b.from && a.to === b.to && a.lines[0] === b.lines[0] && a.lines[a.lines.length - 1] === b.lines[b.lines.length - 1],
);

type Props = {
  lines: string[];
  /** Absolute number of lines[0] (lines dropped from the front so far). */
  base?: number;
  empty?: string;
  className?: string;
};

/** Console surface: stays pinned to the newest line unless the reader scrolls up. */
export function ConsoleLog({ lines, base = 0, empty = "No output yet.", className }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const [away, setAway] = useState(false);

  useLayoutEffect(() => {
    const el = box.current;
    if (el && pinned.current) el.scrollTop = el.scrollHeight;
  }, [lines]);

  const blocks: { from: number; to: number }[] = [];
  const end = base + lines.length;
  for (let k = Math.floor(base / CHUNK) * CHUNK; k < end; k += CHUNK) blocks.push({ from: Math.max(k, base), to: Math.min(k + CHUNK, end) });

  return (
    <div className={cn("relative flex min-h-0 min-w-0 flex-1 flex-col", className)}>
      <div
        ref={box}
        onScroll={(e) => {
          const el = e.currentTarget;
          const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
          pinned.current = atBottom;
          if (atBottom === away) setAway(!atBottom);
        }}
        className="min-h-0 w-full min-w-0 flex-1 overflow-auto overscroll-contain rounded-md border border-line bg-void p-3 font-mono text-[12px] leading-[20px]"
      >
        {lines.length ? blocks.map((b) => <Block key={b.from - (b.from % CHUNK)} from={b.from} to={b.to} lines={lines.slice(b.from - base, b.to - base)} />) : <div className="text-fg-3">{empty}</div>}
      </div>
      {away && (
        <button
          type="button"
          onClick={() => {
            const el = box.current;
            if (el) el.scrollTop = el.scrollHeight;
          }}
          className="absolute bottom-3 right-5 inline-flex h-7 items-center gap-1.5 rounded-md border border-line-2 bg-ink-3 px-2.5 text-[12px] font-medium text-fg shadow-[0_8px_24px_-8px_rgb(0_0_0/0.9)] hover:bg-ink-4"
        >
          <ArrowDown className="size-3.5" />
          Latest
        </button>
      )}
    </div>
  );
}
