/**
 * Dense data table (launcher adminkit DataTable, trimmed): sortable headers,
 * row click, status edge, pagination and loading / error / empty states
 * inside the table.
 */
import { useState, type ReactNode } from "react";
import { AlertTriangle, ArrowDown, ArrowUp, ChevronLeft, ChevronRight, RefreshCw } from "lucide-react";
import { cn } from "../lib/cn";
import { Button } from "./Button";
import { DOT, SkeletonBar, type KitTone } from "./kit";

export interface Column<T> {
  id: string;
  header: ReactNode;
  cell: (row: T) => ReactNode;
  width?: number | string;
  sort?: (row: T) => string | number | null | undefined;
  align?: "left" | "right";
  className?: string;
}

type SortState = { id: string; dir: "asc" | "desc" } | null;

function compare(a: unknown, b: unknown) {
  if (a === b) return 0;
  if (a === null || a === undefined || a === "") return 1;
  if (b === null || b === undefined || b === "") return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: "base" });
}

export function DataTable<T>({
  label,
  rows,
  columns,
  rowKey,
  loading,
  error,
  onRetry,
  empty,
  defaultSort = null,
  onRowClick,
  rowTone,
  pageSize = 50,
  skeleton = 4,
  className,
  bare,
}: {
  label: string;
  rows: T[];
  columns: Column<T>[];
  rowKey: (row: T) => string;
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  empty?: { title: string; body?: ReactNode; action?: ReactNode };
  defaultSort?: SortState;
  onRowClick?: (row: T) => void;
  rowTone?: (row: T) => KitTone | undefined;
  pageSize?: number;
  skeleton?: number;
  className?: string;
  bare?: boolean;
}) {
  const [sort, setSort] = useState<SortState>(defaultSort);
  const [page, setPage] = useState(0);

  const sortCol = sort ? columns.find((c) => c.id === sort.id && c.sort) : undefined;
  const sorted = sortCol && sort ? [...rows].sort((a, b) => compare(sortCol.sort!(a), sortCol.sort!(b)) * (sort.dir === "asc" ? 1 : -1)) : rows;
  const pages = pageSize > 0 ? Math.max(1, Math.ceil(sorted.length / pageSize)) : 1;
  const at = Math.min(page, pages - 1);
  const shown = pageSize > 0 ? sorted.slice(at * pageSize, at * pageSize + pageSize) : sorted;
  const firstLoad = loading && !rows.length;
  const failed = !!error && !rows.length;
  const showFooter = pages > 1;

  const onSort = (id: string) => {
    setPage(0);
    setSort((s) => (s?.id !== id ? { id, dir: "asc" } : s.dir === "asc" ? { id, dir: "desc" } : null));
  };

  return (
    <div aria-label={label} className={cn("min-w-0", !bare && "rounded-lg border border-line", className)}>
      {error && rows.length > 0 && (
        <div className="flex items-center gap-2 border-b border-line bg-bad/[0.05] px-3 py-1.5 text-[12px] text-fg-2">
          <AlertTriangle className="size-3.5 shrink-0 text-bad" />
          <span className="min-w-0 flex-1 truncate">Showing older data. {error}</span>
          {onRetry && (
            <Button size="sm" variant="ghost" onClick={onRetry}>
              Retry
            </Button>
          )}
        </div>
      )}
      <div className="overflow-x-auto">
        <table className="w-full table-fixed border-separate border-spacing-0 text-left text-[12.5px]">
          <colgroup>
            {columns.map((c) => (
              <col key={c.id} style={{ width: c.width }} />
            ))}
          </colgroup>
          <thead>
            <tr>
              {columns.map((c, i) => {
                const on = sort?.id === c.id;
                return (
                  <th
                    key={c.id}
                    scope="col"
                    aria-sort={on ? (sort!.dir === "asc" ? "ascending" : "descending") : undefined}
                    className={cn(
                      "h-9 border-b border-line bg-ink-1 px-3 text-[11.5px] font-medium text-fg-3",
                      c.align === "right" && "text-right",
                      !bare && i === 0 && "rounded-tl-lg",
                      !bare && i === columns.length - 1 && "rounded-tr-lg",
                    )}
                  >
                    {c.sort ? (
                      <button type="button" onClick={() => onSort(c.id)} className={cn("group inline-flex max-w-full items-center gap-1 hover:text-fg", on && "text-fg", c.align === "right" && "flex-row-reverse")}>
                        <span className="truncate">{c.header}</span>
                        {on ? sort!.dir === "asc" ? <ArrowUp className="size-3 shrink-0" /> : <ArrowDown className="size-3 shrink-0" /> : <ArrowDown className="size-3 shrink-0 opacity-0 group-hover:opacity-40" />}
                      </button>
                    ) : (
                      <span className="block truncate">{c.header}</span>
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {firstLoad ? (
              Array.from({ length: skeleton }, (_, i) => (
                <tr key={`sk-${i}`} aria-busy>
                  {columns.map((c, j) => (
                    <td key={c.id} className="h-10 border-b border-line px-3">
                      <SkeletonBar width={`${70 - ((i * 13 + j * 17) % 40)}%`} />
                    </td>
                  ))}
                </tr>
              ))
            ) : failed ? (
              <tr>
                <td colSpan={columns.length} className="px-4 py-8">
                  <div className="flex flex-col items-center gap-2 text-center">
                    <div className="flex items-center gap-2 text-[13px] font-medium text-fg">
                      <AlertTriangle className="size-4 text-bad" />
                      Couldn't load {label.toLowerCase()}
                    </div>
                    <div className="max-w-md text-[12px] text-fg-3">{error}</div>
                    {onRetry && (
                      <Button size="sm" icon={<RefreshCw />} onClick={onRetry}>
                        Retry
                      </Button>
                    )}
                  </div>
                </td>
              </tr>
            ) : !shown.length ? (
              <tr>
                <td colSpan={columns.length} className="px-4 py-10">
                  <div className="flex flex-col items-center gap-1 text-center">
                    <div className="text-[13px] font-medium text-fg-2">{empty?.title ?? "Nothing here"}</div>
                    {empty?.body && <div className="max-w-md text-[12px] leading-relaxed text-fg-3">{empty.body}</div>}
                    {empty?.action && <div className="mt-3">{empty.action}</div>}
                  </div>
                </td>
              </tr>
            ) : (
              shown.map((r, i) => {
                const tone = rowTone?.(r);
                const last = i === shown.length - 1 && !showFooter;
                return (
                  <tr key={rowKey(r)} onClick={onRowClick ? () => onRowClick(r) : undefined} className={cn("group/row transition-colors hover:bg-white/[0.03]", onRowClick && "cursor-pointer")}>
                    {columns.map((c, j) => (
                      <td key={c.id} className={cn("relative h-10 min-w-0 overflow-hidden border-b border-line px-3 align-middle text-fg-2", last && "border-b-0", c.align === "right" && "text-right", c.className)}>
                        {j === 0 && tone && <span className={cn("absolute inset-y-2 left-0 w-[2px] rounded-r", DOT[tone])} />}
                        {c.cell(r)}
                      </td>
                    ))}
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
      {showFooter && !firstLoad && !failed && (
        <div className="flex h-10 items-center gap-3 border-t border-line px-3.5 text-[11.5px] text-fg-3">
          <span className="tabular">
            {at * pageSize + 1}–{at * pageSize + shown.length} of {sorted.length}
          </span>
          <div className="flex-1" />
          <span className="tabular">
            Page {at + 1} of {pages}
          </span>
          <button type="button" aria-label="Previous page" disabled={at === 0} onClick={() => setPage(at - 1)} className="grid size-6 place-items-center rounded border border-line text-fg-2 hover:bg-white/[0.05] disabled:opacity-30">
            <ChevronLeft className="size-3.5" />
          </button>
          <button type="button" aria-label="Next page" disabled={at >= pages - 1} onClick={() => setPage(at + 1)} className="grid size-6 place-items-center rounded border border-line text-fg-2 hover:bg-white/[0.05] disabled:opacity-30">
            <ChevronRight className="size-3.5" />
          </button>
        </div>
      )}
    </div>
  );
}
