/**
 * Panel shell in the launcher's admin layout: a fixed sidebar with grouped
 * sections and counts, a 48px top bar with breadcrumbs and host load, and a
 * scrolling content column. Flash messages show as a toast, bottom right.
 */
import { useEffect, useState, type ComponentType } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import { Boxes, Cloud, Cpu, FileStack, LayoutDashboard, MemoryStick, Network, Plus, Server, Settings2, SlidersHorizontal, X } from "lucide-react";
import { cultApi, flatMetrics, normalizeState } from "../lib/api";
import { cn } from "../lib/cn";
import { EMBED, REMOTE } from "../lib/embed";
import { useRemotePolicy } from "../lib/remote";
import { useFleet } from "../hooks/useFleet";
import { isCrashed, isRunning, SERVER_TABS } from "../lib/servers";
import { DOT, type KitTone } from "./kit";
import { stateTone } from "./Status";

type Item = { to: string; label: string; Icon: ComponentType<{ className?: string }>; count?: string | number | null; tone?: KitTone; end?: boolean };

function SideLink({ to, label, Icon, count, tone, end }: Item) {
  return (
    <NavLink
      to={to}
      end={end}
      className={({ isActive }) =>
        cn(
          "group relative flex h-8 items-center gap-2.5 rounded-md px-2 text-[13px] transition-colors",
          isActive ? "bg-white/[0.07] font-medium !text-fg" : "!text-fg-2 hover:bg-white/[0.035] hover:!text-fg",
        )
      }
    >
      {({ isActive }) => (
        <>
          {isActive && <span className="absolute inset-y-2 -left-2 w-[2px] rounded-r bg-accent" />}
          <Icon className={cn("size-[15px] shrink-0", isActive ? "text-fg" : "text-fg-3 group-hover:text-fg-2")} />
          <span className="min-w-0 flex-1 truncate">{label}</span>
          {count != null && count !== 0 && <span className={cn("font-mono text-[11px] tabular", tone === "bad" ? "text-bad" : tone === "ok" ? "text-ok" : "text-fg-3")}>{count}</span>}
        </>
      )}
    </NavLink>
  );
}

function Group({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="mt-3.5">
      <div className="mb-1 px-2 text-[11px] font-medium text-fg-4">{label}</div>
      <div className="space-y-px">{children}</div>
    </div>
  );
}

const SECTION_LABELS: Record<string, string> = {
  dashboard: "Dashboard",
  servers: "Servers",
  network: "Network",
  builds: "Builds",
  system: "System",
  cloud: "Cloud link",
  profiles: "Config profiles",
  advanced: "Advanced",
};

export function Shell() {
  const { pathname } = useLocation();
  const { rows } = useFleet(12000);
  const [host, setHost] = useState({ name: "", status: "", cpu: null as number | null, mem: null as number | null, reachable: true });
  const [flash, setFlash] = useState<{ msg: string; ok: boolean } | null>(null);

  useEffect(() => {
    let alive = true;
    async function refresh() {
      try {
        const [s, metricsRaw] = await Promise.all([cultApi.status(), cultApi.metrics().catch(() => null)]);
        if (!alive) return;
        const id = (s.identity as Record<string, unknown>) || {};
        const m = flatMetrics(metricsRaw);
        setHost({ name: String(id.display_name || id.node_id || "This node"), status: normalizeState(id.status || "unknown"), cpu: m.cpu_percent ?? null, mem: m.memory_percent ?? null, reachable: true });
      } catch {
        if (alive) setHost((h) => ({ ...h, reachable: false }));
      }
    }
    refresh();
    const t = setInterval(refresh, 8000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  useEffect(() => {
    if (!flash) return;
    const t = setTimeout(() => setFlash(null), flash.ok ? 3200 : 6000);
    return () => clearTimeout(t);
  }, [flash]);

  const online = rows.filter((r) => isRunning(r.status.state)).length;
  const crashed = rows.filter((r) => isCrashed(r.status.state)).length;
  const registered = ["online", "registered", "active"].includes(host.status);
  const nodeTone: KitTone = !host.reachable ? "bad" : registered ? "ok" : "warn";
  const policy = useRemotePolicy();
  const nodeLabel = !host.reachable ? "Agent unreachable" : registered ? "Linked to CultForge" : host.status === "unknown" ? "Checking…" : "Local only";

  // Breadcrumbs from the route: section, then server name and tab.
  const parts = pathname.split("/").filter(Boolean);
  const crumbs: { label: string; to?: string }[] = [];
  if (parts[0]) crumbs.push({ label: SECTION_LABELS[parts[0]] ?? parts[0], to: `/${parts[0]}` });
  if (parts[0] === "servers" && parts[1]) {
    if (parts[1] === "new") crumbs.push({ label: "New server" });
    else {
      const name = rows.find((r) => r.server.server_id === parts[1])?.server.name ?? parts[1];
      crumbs.push({ label: name, to: `/servers/${parts[1]}` });
      const tab = SERVER_TABS.find((t) => t.id === (parts[2] ?? "overview"));
      crumbs.push({ label: tab?.label ?? parts[2] });
    }
  }

  return (
    <div className="flex h-full min-h-0 bg-void">
      <nav aria-label="Panel" className="flex w-[232px] shrink-0 flex-col border-r border-line bg-ink-1">
        {/* In the launcher's frame its own chrome carries the brand. */}
        {!EMBED && (
        <Link to="/dashboard" className="flex h-12 shrink-0 items-center gap-2.5 border-b border-line px-3.5 !text-fg">
          <span className="grid size-7 shrink-0 place-items-center overflow-hidden rounded-md border border-line-2 bg-ink-3">
            <img src="/static/img/logo-disc.png" alt="" className="size-4 object-contain" />
          </span>
          <span className="min-w-0 leading-tight">
            <span className="block truncate text-[13px] font-semibold">CultAgent</span>
            <span className="block truncate text-[11px] text-fg-3">{host.name || "Local panel"}</span>
          </span>
        </Link>
        )}
        <div className="border-b border-line px-2 py-2">
          <Link to="/cloud" className="flex items-center gap-2.5 rounded-md px-2 py-1.5 hover:bg-white/[0.035]">
            <span className={cn("size-2 shrink-0 rounded-full", DOT[nodeTone])} />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[12px] font-medium text-fg">{nodeLabel}</span>
              <span className="block truncate text-[11px] text-fg-3">
                {rows.length ? `${online} of ${rows.length} servers online` : "No servers yet"}
              </span>
            </span>
          </Link>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-4">
          <Group label="Monitor">
            <SideLink to="/dashboard" label="Dashboard" Icon={LayoutDashboard} end />
            <SideLink to="/servers" label="Servers" Icon={Server} end count={crashed ? `${crashed} crashed` : rows.length ? `${online}/${rows.length}` : null} tone={crashed ? "bad" : undefined} />
          </Group>
          {rows.length > 0 && (
            <Group label="Fleet">
              {rows.slice(0, 8).map(({ server, status }) => (
                <NavLink
                  key={server.server_id}
                  to={`/servers/${server.server_id}`}
                  className={({ isActive }) => cn("flex h-8 items-center gap-2.5 rounded-md px-2 text-[13px] transition-colors", isActive ? "bg-white/[0.07] font-medium !text-fg" : "!text-fg-2 hover:bg-white/[0.035] hover:!text-fg")}
                >
                  <span className="grid size-[15px] shrink-0 place-items-center">
                    <span className={cn("size-1.5 rounded-full", DOT[stateTone(status.state)])} />
                  </span>
                  <span className="min-w-0 flex-1 truncate">{server.name}</span>
                  {status.players ? <span className="font-mono text-[11px] text-fg-3 tabular">{status.players}</span> : null}
                </NavLink>
              ))}
              {rows.length > 8 && <SideLink to="/servers" label={`All ${rows.length} servers`} Icon={Server} end />}
            </Group>
          )}
          <Group label="Host">
            <SideLink to="/network" label="Network" Icon={Network} />
            <SideLink to="/builds" label="Builds" Icon={Boxes} />
            <SideLink to="/profiles" label="Config profiles" Icon={FileStack} />
          </Group>
          <Group label="Agent">
            <SideLink to="/cloud" label="Cloud link" Icon={Cloud} />
            <SideLink to="/system" label="System" Icon={Settings2} />
            <SideLink to="/advanced" label="Advanced" Icon={SlidersHorizontal} />
          </Group>
        </div>
        <div className="border-t border-line p-2">
          <Link to="/servers/new" className="flex h-8 items-center justify-center gap-1.5 rounded-md border border-line bg-ink-3 text-[12.5px] font-medium !text-fg transition-colors hover:border-line-2 hover:bg-ink-4">
            <Plus className="size-3.5" />
            New server
          </Link>
        </div>
      </nav>

      <div className="relative flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center gap-3 border-b border-line bg-void px-4">
          <div className="flex min-w-0 items-center gap-1.5 text-[12.5px]">
            {crumbs.map((c, i) => {
              const last = i === crumbs.length - 1;
              return (
                <span key={`${c.label}-${i}`} className="flex min-w-0 items-center gap-1.5">
                  {i > 0 && <span className="text-fg-4">/</span>}
                  {c.to && !last ? (
                    <Link to={c.to} className="truncate !text-fg-3 hover:!text-fg">
                      {c.label}
                    </Link>
                  ) : (
                    <span className={cn("truncate", last ? "font-medium text-fg" : "text-fg-3")}>{c.label}</span>
                  )}
                </span>
              );
            })}
          </div>
          <div className="flex-1" />
          <div className="flex items-center gap-4 text-[12px] text-fg-3">
            {host.cpu != null && (
              <span className="flex items-center gap-1.5" title="Host CPU">
                <Cpu className="size-3.5" />
                <span className="font-mono text-fg-2 tabular">{Math.round(host.cpu)}%</span>
              </span>
            )}
            {host.mem != null && (
              <span className="flex items-center gap-1.5" title="Host memory">
                <MemoryStick className="size-3.5" />
                <span className="font-mono text-fg-2 tabular">{Math.round(host.mem)}%</span>
              </span>
            )}
            <span className="inline-flex h-7 items-center gap-2 rounded-md border border-line px-2.5">
              <span className={cn("size-1.5 rounded-full", host.reachable ? "bg-ok" : "bg-bad")} />
              <span className="font-medium text-fg-2">{!host.reachable ? "Offline" : REMOTE ? (policy?.level ? `Remote · ${policy.level}` : "Remote") : "Local"}</span>
            </span>
          </div>
        </header>

        <main className="relative min-h-0 flex-1 overflow-y-auto">
          <div className="min-h-full px-6 py-5 pb-16">
            <Outlet context={{ setFlash }} />
          </div>
        </main>

        {flash && (
          <div role="status" className={cn("cf-bottom-safe absolute bottom-4 right-4 z-40 flex max-w-[420px] items-start gap-2.5 rounded-lg border bg-ink-3 py-2.5 pl-3.5 pr-2 text-[12.5px] shadow-[0_16px_48px_-12px_rgb(0_0_0/0.9)]", flash.ok ? "border-line-2" : "border-bad/40")}>
            <span className={cn("mt-1.5 size-1.5 shrink-0 rounded-full", flash.ok ? "bg-ok" : "bg-bad")} />
            <span className="min-w-0 flex-1 break-words text-fg">{flash.msg}</span>
            <button type="button" aria-label="Dismiss" onClick={() => setFlash(null)} className="grid size-5 shrink-0 place-items-center rounded text-fg-3 hover:bg-white/[0.06] hover:text-fg">
              <X className="size-3.5" />
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

export type ShellOutlet = {
  setFlash: (f: { msg: string; ok: boolean } | null) => void;
};
