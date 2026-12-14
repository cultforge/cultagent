/**
 * Admin kit for the CultAgent panel, ported from the Gen3 launcher's adminkit:
 * status pills, panels, stat strips, callouts, underline tabs, form fields,
 * settings sections with a sticky save bar, and empty / error states.
 */
import { useEffect, useState, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes, type TextareaHTMLAttributes } from "react";
import { NavLink } from "react-router-dom";
import { AlertTriangle, RefreshCw, Search, X } from "lucide-react";
import { cn } from "../lib/cn";
import { Button } from "./Button";
import { useBlock } from "../lib/remote";

export type KitTone = "neutral" | "accent" | "ok" | "warn" | "bad" | "info";

const PILL: Record<KitTone, string> = {
  neutral: "bg-white/[0.05] text-fg-2",
  accent: "bg-accent/12 text-accent",
  ok: "bg-ok/10 text-ok",
  warn: "bg-warn/10 text-warn",
  bad: "bg-bad/10 text-bad",
  info: "bg-info/10 text-info",
};
export const DOT: Record<KitTone, string> = {
  neutral: "bg-fg-3",
  accent: "bg-accent",
  ok: "bg-ok",
  warn: "bg-warn",
  bad: "bg-bad",
  info: "bg-info",
};
export const TEXT: Record<KitTone, string> = {
  neutral: "text-fg-2",
  accent: "text-accent",
  ok: "text-ok",
  warn: "text-warn",
  bad: "text-bad",
  info: "text-info",
};

/** Status in a table cell or header: a dot plus a word. */
export function StatusPill({ tone = "neutral", children, dot = true, className }: { tone?: KitTone; children: ReactNode; dot?: boolean; className?: string }) {
  return (
    <span className={cn("inline-flex h-5 max-w-full items-center gap-1.5 whitespace-nowrap rounded-[5px] px-1.5 text-[11px] font-medium", PILL[tone], className)}>
      {dot && <span className={cn("size-1.5 shrink-0 rounded-full", DOT[tone])} />}
      <span className="truncate">{children}</span>
    </span>
  );
}

export function Mono({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn("select-text font-mono text-[11.5px] text-fg-2", className)}>{children}</span>;
}

export function ago(at: number, now = Date.now()): string {
  const s = Math.max(0, Math.round((now - at) / 1000));
  if (s < 45) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h}h ago`;
  const d = Math.round(h / 24);
  if (d < 30) return `${d}d ago`;
  return new Date(at).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

/** "5m ago", exact time on hover. Accepts ms, seconds or an ISO string. */
export function RelTime({ at, className }: { at: number | string | null | undefined; className?: string }) {
  const [, setTick] = useState(0);
  useEffect(() => {
    const t = window.setInterval(() => setTick((n) => n + 1), 30_000);
    return () => window.clearInterval(t);
  }, []);
  let ms = typeof at === "string" ? Date.parse(at) : typeof at === "number" ? at : NaN;
  if (Number.isFinite(ms) && ms < 1e12) ms *= 1000;
  if (!Number.isFinite(ms)) return <span className={cn("text-fg-4", className)}>—</span>;
  return (
    <time dateTime={new Date(ms).toISOString()} title={new Date(ms).toLocaleString()} className={cn("whitespace-nowrap tabular", className)}>
      {ago(ms)}
    </time>
  );
}

export function SkeletonBar({ width = "60%", className }: { width?: string | number; className?: string }) {
  return <span className={cn("block h-2.5 animate-pulse rounded bg-white/[0.06]", className)} style={{ width }} />;
}

/** A bordered block with a header row. */
export function Panel({ title, meta, actions, children, className, bodyClassName, flush }: { title: ReactNode; meta?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; bodyClassName?: string; flush?: boolean }) {
  return (
    <section className={cn("min-w-0 rounded-lg border border-line bg-ink-1", className)}>
      <header className="flex h-10 items-center gap-3 border-b border-line px-4">
        <h2 className="m-0 min-w-0 truncate text-[13px] font-semibold text-fg">{title}</h2>
        {meta && <span className="truncate text-[11.5px] text-fg-3 tabular">{meta}</span>}
        <div className="flex-1" />
        {actions}
      </header>
      <div className={cn(flush ? "" : "p-4", bodyClassName)}>{children}</div>
    </section>
  );
}

export interface Stat {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  tone?: KitTone;
}

/** A sober row of numbers. */
export function StatStrip({ items, className }: { items: Stat[]; className?: string }) {
  return (
    <div className={cn("grid divide-x divide-line overflow-hidden rounded-lg border border-line bg-ink-1", className)} style={{ gridTemplateColumns: `repeat(${items.length}, minmax(0, 1fr))` }}>
      {items.map((s) => (
        <div key={s.label} className="min-w-0 px-4 py-3">
          <div className="truncate text-[11.5px] text-fg-3">{s.label}</div>
          <div className={cn("mt-1 truncate text-[20px] font-semibold leading-none tracking-[-0.01em] tabular", s.tone && s.tone !== "neutral" ? TEXT[s.tone] : "text-fg")}>{s.value}</div>
          <div className="mt-1.5 truncate text-[11px] text-fg-3">{s.sub ?? " "}</div>
        </div>
      ))}
    </div>
  );
}

/** A thin usage bar; tone follows the value unless given. */
export function Meter({ value, tone }: { value: number | null | undefined; tone?: KitTone }) {
  const v = Math.max(0, Math.min(100, Number(value ?? 0)));
  const t = tone ?? (v >= 90 ? "bad" : v >= 75 ? "warn" : "accent");
  return (
    <div className="h-1 w-full overflow-hidden rounded-full bg-white/[0.06]">
      <div className={cn("h-full rounded-full transition-[width] duration-500", DOT[t])} style={{ width: `${v}%` }} />
    </div>
  );
}

const CALLOUT_BORDER: Record<KitTone, string> = {
  neutral: "border-line",
  accent: "border-accent/30",
  ok: "border-ok/25",
  warn: "border-warn/30",
  bad: "border-bad/30",
  info: "border-info/30",
};

/** Inline banner: degraded service, login needed, restart required. */
export function Callout({ tone = "neutral", icon, title, children, action, className }: { tone?: KitTone; icon?: ReactNode; title: ReactNode; children?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex items-center gap-3 rounded-lg border bg-ink-1 px-3.5 py-2.5", CALLOUT_BORDER[tone], className)}>
      {icon && <span className={cn("shrink-0 [&>svg]:size-4", TEXT[tone])}>{icon}</span>}
      <div className="min-w-0 flex-1">
        <div className="text-[12.5px] font-medium text-fg">{title}</div>
        {children && <div className="mt-0.5 text-[12px] leading-relaxed text-fg-3">{children}</div>}
      </div>
      {action}
    </div>
  );
}

/** Underline tabs on a header's bottom rule, driven by the router. */
export function RouteTabs({ tabs, className }: { tabs: { to: string; label: string; end?: boolean; count?: ReactNode }[]; className?: string }) {
  return (
    <nav className={cn("-mb-px flex items-center gap-5 overflow-x-auto", className)}>
      {tabs.map((t) => (
        <NavLink
          key={t.to}
          to={t.to}
          end={t.end}
          className={({ isActive }) =>
            cn(
              "flex h-9 shrink-0 items-center gap-1.5 border-b-2 text-[12.5px] transition-colors",
              isActive ? "border-accent font-medium !text-fg" : "border-transparent !text-fg-3 hover:!text-fg-2",
            )
          }
        >
          {t.label}
          {t.count != null && <span className="font-mono text-[11px] text-fg-4 tabular">{t.count}</span>}
        </NavLink>
      ))}
    </nav>
  );
}

/** Underline tabs for in-page state. */
export function Tabs<T extends string>({ tabs, value, onChange, className }: { tabs: { id: T; label: string; count?: number | null }[]; value: T; onChange: (v: T) => void; className?: string }) {
  return (
    <div role="tablist" className={cn("-mb-px flex items-center gap-5 border-b border-line", className)}>
      {tabs.map((t) => {
        const on = t.id === value;
        return (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={on}
            onClick={() => onChange(t.id)}
            className={cn("-mb-px flex h-9 items-center gap-1.5 border-b-2 text-[12.5px] transition-colors", on ? "border-accent font-medium text-fg" : "border-transparent text-fg-3 hover:text-fg-2")}
          >
            {t.label}
            {t.count != null && <span className="font-mono text-[11px] text-fg-4 tabular">{t.count}</span>}
          </button>
        );
      })}
    </div>
  );
}

/* ------------------------------------------------------------------- forms */

export const inputCls =
  "w-full rounded-md border border-line bg-ink-2 px-2.5 text-[13px] text-fg outline-none transition-colors placeholder:text-fg-4 focus:border-accent/60 disabled:opacity-50";

export function TextInput({ className, invalid, ...rest }: InputHTMLAttributes<HTMLInputElement> & { invalid?: boolean }) {
  return <input spellCheck={false} autoComplete="off" aria-invalid={invalid || undefined} className={cn(inputCls, "h-8", invalid && "border-bad/60", className)} {...rest} />;
}

export function TextArea({ className, ...rest }: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea spellCheck={false} className={cn(inputCls, "min-h-[76px] resize-y py-2 leading-relaxed", className)} {...rest} />;
}

export function Select({ className, children, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select className={cn(inputCls, "h-8 cursor-pointer pr-7", className)} {...rest}>
      {children}
    </select>
  );
}

export function Field({ label, hint, error, children, className, aside }: { label: ReactNode; hint?: ReactNode; error?: string | false | null; children: ReactNode; className?: string; aside?: ReactNode }) {
  return (
    <div role="group" className={cn("min-w-0", className)}>
      <div className="mb-1.5 flex items-baseline justify-between gap-3">
        <span className="text-[12.5px] font-medium text-fg-2">{label}</span>
        {aside && <span className="text-[11px] text-fg-4 tabular">{aside}</span>}
      </div>
      {children}
      {error ? <div className="mt-1 text-[11.5px] text-bad">{error}</div> : hint ? <div className="mt-1 text-[11.5px] leading-relaxed text-fg-3">{hint}</div> : null}
    </div>
  );
}

/** Title and description on the left, controls on the right. */
export function SettingsSection({ title, desc, children, className }: { title: ReactNode; desc?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={cn("grid gap-x-10 gap-y-3 border-b border-line py-6 first:pt-1 last:border-0 min-[1200px]:grid-cols-[280px_minmax(0,640px)]", className)}>
      <div>
        <h2 className="m-0 text-[13.5px] font-semibold text-fg">{title}</h2>
        {desc && <p className="m-0 mt-1 text-[12px] leading-relaxed text-fg-3">{desc}</p>}
      </div>
      <div className="min-w-0 space-y-4">{children}</div>
    </section>
  );
}

export function ToggleRow({ label, hint, children }: { label: ReactNode; hint?: ReactNode; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-6 rounded-md border border-line bg-ink-1 px-3.5 py-3">
      <div className="min-w-0">
        <div className="text-[12.5px] font-medium text-fg">{label}</div>
        {hint && <div className="mt-0.5 text-[11.5px] leading-relaxed text-fg-3">{hint}</div>}
      </div>
      {children}
    </div>
  );
}

export function Switch({ checked, onChange, label, disabled, gate }: { checked: boolean; onChange: (v: boolean) => void; label: string; disabled?: boolean; gate?: string }) {
  const blocked = useBlock(gate);
  return (
    <button
      title={blocked ?? undefined}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled || !!blocked}
      onClick={() => onChange(!checked)}
      className={cn("relative h-5 w-9 shrink-0 rounded-full transition-colors disabled:opacity-40", checked ? "bg-accent" : "bg-white/[0.12]")}
    >
      <span className={cn("absolute top-0.5 size-4 rounded-full bg-[#fff] transition-[left] duration-150", checked ? "left-[18px]" : "left-0.5")} />
    </button>
  );
}

/** Sticky "Unsaved changes" bar at the bottom of a settings page. */
export function SaveBar({ dirty, saving, onDiscard, onSave, blocked, label = "Unsaved changes", gate }: { dirty: boolean; saving?: boolean; onDiscard: () => void; onSave: () => void; blocked?: string | null; label?: ReactNode; gate?: string }) {
  blocked = useBlock(gate) ?? blocked;
  if (!dirty) return null;
  return (
    <div role="status" className="cf-bottom-safe sticky bottom-4 z-20 mx-auto mt-6 flex max-w-[920px] items-center gap-3 rounded-lg border border-line-2 bg-ink-3 py-2 pl-4 pr-2 shadow-[0_16px_48px_-12px_rgb(0_0_0/0.9)]">
      <span className="size-1.5 shrink-0 rounded-full bg-warn" />
      <span className="min-w-0 flex-1 truncate text-[12.5px] text-fg">
        {label}
        {blocked && <span className="ml-2 text-bad">{blocked}</span>}
      </span>
      <Button size="sm" variant="ghost" onClick={onDiscard} disabled={saving}>
        Discard
      </Button>
      <Button size="sm" variant="primary" onClick={onSave} loading={saving} disabled={!!blocked}>
        Save changes
      </Button>
    </div>
  );
}

export function DangerZone({ children, title = "Danger zone", className }: { children: ReactNode; title?: string; className?: string }) {
  return (
    <section className={cn("rounded-lg border border-bad/30", className)}>
      <h3 className="m-0 border-b border-bad/20 px-4 py-2.5 text-[12.5px] font-semibold text-bad">{title}</h3>
      <div className="divide-y divide-bad/15">{children}</div>
    </section>
  );
}

export function DangerRow({ title, desc, action }: { title: ReactNode; desc: ReactNode; action: ReactNode }) {
  return (
    <div className="flex items-center gap-4 px-4 py-3">
      <div className="min-w-0 flex-1">
        <div className="text-[12.5px] font-medium text-fg">{title}</div>
        <div className="mt-0.5 text-[11.5px] leading-relaxed text-fg-3">{desc}</div>
      </div>
      <div className="shrink-0">{action}</div>
    </div>
  );
}

/* ------------------------------------------------------------------ states */

export function EmptyState({ title, body, action, className }: { title: ReactNode; body?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-col items-center gap-1 px-4 py-10 text-center", className)}>
      <div className="text-[13px] font-medium text-fg-2">{title}</div>
      {body && <div className="max-w-md text-[12px] leading-relaxed text-fg-3">{body}</div>}
      {action && <div className="mt-3">{action}</div>}
    </div>
  );
}

export function ErrorState({ what, error, onRetry, className }: { what: string; error: string; onRetry?: () => void; className?: string }) {
  return (
    <div className={cn("flex flex-col items-center gap-2 px-4 py-8 text-center", className)}>
      <div className="flex items-center gap-2 text-[13px] font-medium text-fg">
        <AlertTriangle className="size-4 text-bad" />
        Couldn't load {what}
      </div>
      <div className="max-w-md text-[12px] text-fg-3">{error}</div>
      {onRetry && (
        <Button size="sm" icon={<RefreshCw className="size-3" />} onClick={onRetry}>
          Retry
        </Button>
      )}
    </div>
  );
}

/** Label / value rows for detail panels. */
export function KeyValues({ rows, className }: { rows: Array<[ReactNode, ReactNode]>; className?: string }) {
  return (
    <dl className={cn("m-0 divide-y divide-line text-[12.5px]", className)}>
      {rows.map(([k, v], i) => (
        <div key={i} className="grid grid-cols-[minmax(110px,38%)_minmax(0,1fr)] items-baseline gap-3 py-1.5 first:pt-0 last:pb-0">
          <dt className="text-fg-3">{k}</dt>
          <dd className="m-0 min-w-0 break-words text-fg">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

/* ----------------------------------------------------------------- toolbar */

export function Toolbar({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("flex min-h-8 flex-wrap items-center gap-2", className)}>{children}</div>;
}

export function SearchField({ value, onChange, placeholder, width = 260 }: { value: string; onChange: (v: string) => void; placeholder: string; width?: number }) {
  return (
    <label className="flex h-8 items-center gap-2 rounded-md border border-line bg-ink-1 px-2.5 transition-colors focus-within:border-accent/60" style={{ width }}>
      <Search className="size-3.5 shrink-0 text-fg-3" />
      <input value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} spellCheck={false} autoComplete="off" className="min-w-0 flex-1 bg-transparent text-[12.5px] text-fg outline-none placeholder:text-fg-4" />
      {value && (
        <button type="button" aria-label="Clear search" onClick={() => onChange("")} className="text-fg-3 hover:text-fg">
          <X className="size-3.5" />
        </button>
      )}
    </label>
  );
}

export function FilterChip({ on, onClick, children, count, tone }: { on: boolean; onClick: () => void; children: ReactNode; count?: number | null; tone?: KitTone }) {
  return (
    <button
      type="button"
      aria-pressed={on}
      onClick={onClick}
      className={cn("inline-flex h-7 items-center gap-1.5 rounded-md border px-2.5 text-[12px] font-medium transition-colors", on ? "border-line-2 bg-white/[0.07] text-fg" : "border-line text-fg-3 hover:border-line-2 hover:text-fg-2")}
    >
      {tone && tone !== "neutral" && <span className={cn("size-1.5 rounded-full", DOT[tone])} />}
      {children}
      {count != null && <span className={cn("font-mono text-[11px] tabular", on ? "text-fg-2" : "text-fg-4")}>{count}</span>}
    </button>
  );
}

export function EntityCell({ lead, title, sub, className }: { lead?: ReactNode; title: ReactNode; sub?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex min-w-0 items-center gap-2.5", className)}>
      {lead}
      <div className="min-w-0 leading-tight">
        <div className="truncate text-[12.5px] font-medium text-fg">{title}</div>
        {sub && <div className="truncate text-[11px] text-fg-3">{sub}</div>}
      </div>
    </div>
  );
}
