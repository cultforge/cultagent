import type { ReactNode } from "react";

/**
 * Page title row, ruled off from the content below (launcher adminkit PageHeader).
 * The shell pads the content column; the negative margins let the rule run edge to edge.
 */
export function PageHeader({ title, subtitle, actions, meta, tabs }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode; meta?: ReactNode; tabs?: ReactNode }) {
  return (
    <div className={["-mx-6 -mt-5 mb-5 border-b border-line px-6", tabs ? "pt-5" : "py-5"].join(" ")}>
      <div className="flex items-start justify-between gap-6">
        <div className="min-w-0">
          <div className="flex min-w-0 flex-wrap items-center gap-2.5">
            <h1 className="m-0 truncate text-[18px] font-semibold tracking-[-0.01em] text-fg">{title}</h1>
            {meta}
          </div>
          {subtitle ? <p className="m-0 mt-1 max-w-[760px] text-[12.5px] leading-relaxed text-fg-3">{subtitle}</p> : null}
        </div>
        {actions ? <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
      {tabs && <div className="mt-3">{tabs}</div>}
    </div>
  );
}
