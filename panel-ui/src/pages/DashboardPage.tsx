import { useEffect, useState } from "react";
import { Link, useOutletContext } from "react-router-dom";
import { AlertTriangle, LogIn, Plus } from "lucide-react";
import { Button } from "../components/Button";
import { FleetTable } from "../components/FleetTable";
import { JoinCard } from "../components/JoinCard";
import { Callout, KeyValues, Panel, StatStrip, StatusPill, type KitTone } from "../components/kit";
import { PageHeader } from "../components/PageHeader";
import type { ShellOutlet } from "../components/Shell";
import { useFleet } from "../hooks/useFleet";
import { cultApi, humanizeError, type DashboardResponse, type JoinInfo } from "../lib/api";
import { runServerAction } from "../lib/actionLatency";
import { fleetStats, isCrashed, isRunning } from "../lib/servers";

const WORKERS = ["api", "auth", "guilds", "invite"] as const;

const pct = (v: number | null | undefined) => (v != null ? `${Math.round(v)}%` : "—");
const loadTone = (v: number | null | undefined): KitTone => (v == null ? "neutral" : v >= 90 ? "bad" : v >= 75 ? "warn" : "neutral");

export function DashboardPage() {
  const { setFlash } = useOutletContext<ShellOutlet>();
  const { rows, metrics, loading, error, refresh } = useFleet(8000);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [join, setJoin] = useState<JoinInfo | null>(null);
  const [dash, setDash] = useState<DashboardResponse | null>(null);
  const [dashError, setDashError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      cultApi
        .dashboard()
        .then((d) => {
          if (!alive) return;
          setDash(d);
          setDashError(null);
        })
        .catch((e) => alive && setDashError(humanizeError(e)));
    load();
    const t = setInterval(load, 20000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  // Join address for the first running server (else the first one).
  const primary = rows.find((r) => isRunning(r.status.state)) ?? rows[0];
  const primaryId = primary?.server.server_id;
  useEffect(() => {
    if (!primaryId) {
      setJoin(null);
      return;
    }
    let alive = true;
    cultApi
      .server(primaryId)
      .then((d) => alive && setJoin(d.join || null))
      .catch(() => alive && setJoin(null));
    return () => {
      alive = false;
    };
  }, [primaryId]);

  async function act(id: string, action: "start" | "stop" | "restart") {
    setBusyId(id);
    try {
      await runServerAction(action, () => cultApi.action(id, action));
      setFlash({ msg: action === "start" ? "Starting…" : action === "stop" ? "Stopping…" : "Restarting…", ok: true });
      await refresh();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setBusyId(null);
    }
  }

  const stats = fleetStats(rows);
  const crashed = rows.filter((r) => isCrashed(r.status.state));
  const identity = (dash?.status?.identity as Record<string, unknown> | undefined) || {};
  const registered = Boolean(identity.registered);
  const guildId = (identity.guild_id as string | null | undefined) || null;
  const services = dash?.cloud_health || {};
  const needsLogin = dash != null && (!registered || Boolean(dash.guild?.needs_login) || Boolean(dash.builds?.needs_login));

  return (
    <>
      <PageHeader
        title="Dashboard"
        subtitle="This host's Minecraft servers, its load and its link to CultForge."
        actions={
          <Button variant="primary" icon={<Plus />} href="/panel/servers/new">
            New server
          </Button>
        }
      />

      <div className="space-y-5">
        {crashed.length > 0 && (
          <Callout
            tone="bad"
            icon={<AlertTriangle />}
            title={`${crashed.length} server${crashed.length === 1 ? "" : "s"} crashed`}
            action={
              <Button gate="POST /v1/servers/{id}/start" size="sm" variant="danger" loading={busyId === crashed[0].server.server_id} onClick={() => act(crashed[0].server.server_id, "start")}>
                Start {crashed[0].server.name}
              </Button>
            }
          >
            {crashed.map((c) => c.server.name).join(", ")}
          </Callout>
        )}
        {needsLogin && (
          <Callout
            tone="info"
            icon={<LogIn />}
            title="This agent isn't signed in to CultForge"
            action={
              <Button
                size="sm"
                onClick={() =>
                  navigator.clipboard
                    .writeText("cf-agent login")
                    .then(() => setFlash({ msg: "Copied: cf-agent login", ok: true }))
                    .catch(() => setFlash({ msg: "Copy failed", ok: false }))
                }
              >
                Copy login command
              </Button>
            }
          >
            Local servers work as usual. Run <code className="text-fg-2">cf-agent login</code> to clone guild servers and deploy builds.
          </Callout>
        )}

        <StatStrip
          items={[
            { label: "Servers online", value: loading ? "—" : `${stats.online} / ${stats.total}`, sub: stats.crashed ? `${stats.crashed} crashed` : `${stats.offline} stopped`, tone: stats.crashed ? "bad" : stats.online ? "ok" : "neutral" },
            { label: "Players", value: loading ? "—" : stats.players, sub: stats.maxPlayers ? `of ${stats.maxPlayers} slots` : "across all servers" },
            { label: "CPU", value: pct(metrics.cpu_percent), sub: "host", tone: loadTone(metrics.cpu_percent) },
            { label: "Memory", value: pct(metrics.memory_percent), sub: metrics.memory_used_gb != null ? `${metrics.memory_used_gb} of ${metrics.memory_total_gb} GB` : "host", tone: loadTone(metrics.memory_percent) },
            { label: "Disk", value: pct(metrics.disk_percent), sub: "agent volume", tone: loadTone(metrics.disk_percent) },
          ]}
        />

        <div className="grid items-start gap-5 min-[1200px]:grid-cols-[minmax(0,1fr)_360px]">
          <Panel
            title="Servers"
            meta={rows.length ? `${rows.length}` : undefined}
            flush
            actions={
              <Link to="/servers" className="text-[12px] font-medium !text-fg-3 hover:!text-fg">
                View all
              </Link>
            }
          >
            <FleetTable
              bare
              compact
              rows={rows.slice(0, 8)}
              loading={loading}
              error={error}
              onRetry={() => refresh().catch(() => undefined)}
              busyId={busyId}
              onAction={act}
              empty={{
                title: "No servers yet",
                body: "Install a loader from scratch, clone a guild server, or deploy a published build.",
                action: (
                  <div className="flex gap-2">
                    <Button variant="primary" href="/panel/servers/new?path=scratch">
                      New server
                    </Button>
                    <Button href="/panel/servers/new?path=clone">Clone guild server</Button>
                    <Button href="/panel/servers/new?path=build">Deploy build</Button>
                  </div>
                ),
              }}
            />
          </Panel>

          <div className="space-y-5">
            <Panel
              title="CultForge link"
              actions={
                <Link to="/cloud" className="text-[12px] font-medium !text-fg-3 hover:!text-fg">
                  Details
                </Link>
              }
            >
              {dash == null && !dashError ? (
                <div className="text-[12.5px] text-fg-3">Checking…</div>
              ) : dashError && dash == null ? (
                <div className="text-[12.5px] text-bad">{dashError}</div>
              ) : (
                <>
                  <KeyValues
                    rows={[
                      ["Status", registered ? <StatusPill tone="ok">Linked</StatusPill> : <StatusPill tone="warn">Local only</StatusPill>],
                      ["Guild", guildId ? <span className="font-mono text-[11.5px]">{guildId}</span> : <span className="text-fg-3">None</span>],
                      ["Guild servers", dash?.guild?.server_count ?? "—"],
                      ["Guild builds", dash?.builds?.count ?? "—"],
                      ["Java", dash?.java?.ok ? dash.java.version || "found" : <span className="text-warn">not found</span>],
                    ]}
                  />
                  <div className="mt-3 flex flex-wrap gap-1.5 border-t border-line pt-3">
                    {WORKERS.map((w) => {
                      const info = services[w];
                      return (
                        <span key={w} title={info?.base || info?.error || w}>
                          <StatusPill tone={info == null ? "neutral" : info.ok ? "ok" : "bad"}>{w}</StatusPill>
                        </span>
                      );
                    })}
                  </div>
                  {dash?.cloud_warning && <p className="m-0 mt-2 text-[12px] leading-relaxed text-fg-3">{dash.cloud_warning}</p>}
                </>
              )}
            </Panel>
            {primary && <JoinCard join={join} port={primary.server.port} title={`Join ${primary.server.name}`} onCopied={(ok) => setFlash({ msg: ok ? "Address copied" : "Copy failed", ok })} />}
          </div>
        </div>
      </div>
    </>
  );
}
