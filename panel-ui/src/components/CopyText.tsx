import { useState } from "react";
import { Check, Copy } from "lucide-react";
import { cn } from "../lib/cn";

/** Monospace value with a copy button that shows on hover. */
export function CopyText({ value, className }: { value: string; className?: string }) {
  const [done, setDone] = useState(false);
  if (!value) return <span className="text-fg-4">—</span>;
  return (
    <span className={cn("group/id inline-flex min-w-0 max-w-full items-center gap-1", className)}>
      <span className="truncate select-text font-mono text-[11.5px] text-fg-3" title={value}>
        {value}
      </span>
      <button
        type="button"
        aria-label={`Copy ${value}`}
        className="grid size-5 shrink-0 place-items-center rounded text-fg-4 opacity-0 transition-opacity hover:bg-white/[0.06] hover:text-fg focus-visible:opacity-100 group-hover/id:opacity-100"
        onClick={(e) => {
          e.stopPropagation();
          navigator.clipboard
            ?.writeText(value)
            .then(() => {
              setDone(true);
              setTimeout(() => setDone(false), 1200);
            })
            .catch(() => undefined);
        }}
      >
        {done ? <Check className="size-3 text-ok" /> : <Copy className="size-3" />}
      </button>
    </span>
  );
}
