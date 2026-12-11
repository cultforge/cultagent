import type { ReactNode } from "react";

export function Section({ title, description, action, children }: { title: string; description?: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h2 className="m-0 text-[13.5px] font-semibold text-fg">{title}</h2>
          {description ? <p className="m-0 mt-0.5 text-[12px] text-fg-3">{description}</p> : null}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}
