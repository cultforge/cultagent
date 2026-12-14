import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { cn } from "../lib/cn";
import { useBlock } from "../lib/remote";

type Variant = "primary" | "danger" | "ghost" | "default" | "outline";
type Size = "sm" | "md" | "xl";

type Props = {
  children?: ReactNode;
  className?: string;
  variant?: Variant;
  size?: Size;
  disabled?: boolean;
  loading?: boolean;
  icon?: ReactNode;
  title?: string;
  onClick?: () => void;
  type?: "button" | "submit";
  href?: string;
  target?: string;
  rel?: string;
  /** Remote mode: "METHOD /v1/path" or a /v1/command name; disabled with the agent's reason when not allowed. */
  gate?: string;
};

// Same variants as the launcher's ui/Button ("default" is its "secondary").
const VARIANTS: Record<Variant, string> = {
  primary: "bg-accent !text-accent-ink font-semibold hover:brightness-110 active:brightness-95",
  default: "bg-ink-3 !text-fg border border-line hover:bg-ink-4 hover:border-line-2",
  outline: "border border-line-2 !text-fg hover:bg-white/[0.05]",
  ghost: "!text-fg-2 hover:!text-fg hover:bg-white/[0.06]",
  danger: "bg-bad/10 !text-bad border border-bad/25 hover:bg-bad/20",
};

const SIZES: Record<Size, string> = {
  sm: "h-7 px-2.5 text-[12px] gap-1.5 rounded-md",
  md: "h-8 px-3 text-[12.5px] gap-1.5 rounded-md",
  xl: "h-9 px-3.5 text-[13px] gap-2 rounded-lg",
};

/** Map /panel/... full paths onto the React Router basename (/panel). */
function panelTo(href: string): string | null {
  if (/^https?:\/\//i.test(href)) return null;
  if (href.startsWith("/panel/") || href === "/panel") {
    const rest = href.slice("/panel".length) || "/";
    return rest.startsWith("/") ? rest : `/${rest}`;
  }
  if (href.startsWith("/")) return href;
  return null;
}

export function Spinner({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={cn("size-3.5 animate-spin", className)} fill="none" aria-hidden>
      <circle cx="12" cy="12" r="9" stroke="currentColor" strokeOpacity=".2" strokeWidth="3" />
      <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  );
}

export function Button({ children, className, variant = "default", size = "md", disabled, loading, icon, title, onClick, type = "button", href, target, rel, gate }: Props) {
  const blocked = useBlock(gate);
  if (blocked) disabled = true;
  const cls = cn(
    "inline-flex select-none items-center justify-center whitespace-nowrap font-medium transition-[background,color,filter,border-color] duration-150 [&_svg]:size-3.5 [&_svg]:shrink-0",
    VARIANTS[variant],
    SIZES[size],
    (disabled || loading) && "pointer-events-none opacity-40",
    className,
  );
  const body = (
    <>
      {loading ? <Spinner /> : icon}
      {children}
    </>
  );

  if (href) {
    const to = panelTo(href);
    if (to) {
      return (
        <Link className={cls} to={to} onClick={onClick} title={title}>
          {body}
        </Link>
      );
    }
    const external = /^https?:\/\//i.test(href);
    return (
      <a className={cls} href={href} title={title} target={target ?? (external ? "_blank" : undefined)} rel={rel ?? (external ? "noopener noreferrer" : undefined)}>
        {body}
      </a>
    );
  }
  const button = (
    <button type={type} className={cls} disabled={disabled || loading} onClick={onClick} title={title}>
      {body}
    </button>
  );
  // A disabled button gets no hover, so the reason sits on a wrapper.
  return blocked ? <span className="inline-flex cursor-not-allowed" title={blocked}>{button}</span> : button;
}
