import type { ServerRecord } from "../lib/api";
import { cn } from "../lib/cn";
import { scopeBadge } from "../lib/servers";

const DOTS: Record<string, string> = { guild: "bg-accent", personal: "bg-info", local: "bg-fg-3" };

type Props = {
  server: ServerRecord;
  className?: string;
  /** Use longer copy on server detail headers (e.g. "Guild server"). */
  detailed?: boolean;
};

/** Where a server comes from, as a chip: guild, personal cloud or local. */
export function ScopeBadge({ server, className, detailed = false }: Props) {
  const badge = scopeBadge(server);
  const text = detailed && badge.scope === "guild" ? "Guild server" : detailed && badge.scope === "personal" ? "Personal cloud" : badge.label;
  return (
    <span className={cn("inline-flex h-5 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-[5px] border border-line px-1.5 text-[11px] font-medium text-fg-2", className)}>
      <span className={cn("size-1.5 rounded-full", DOTS[badge.scope] || DOTS.local)} />
      {text}
    </span>
  );
}
