import { useCallback, useEffect, useState } from "react";
import { Link, useOutletContext } from "react-router-dom";
import { ConsoleInput } from "../components/ConsoleInput";
import { ConsoleLog, lineText } from "../components/ConsoleLog";
import { CopyText } from "../components/CopyText";
import { DataTable } from "../components/DataTable";
import { JoinCard } from "../components/JoinCard";
import { KeyValues, Meter, Panel, RelTime } from "../components/kit";
import type { ServerOutlet } from "../layouts/ServerLayout";
import { cultApi, flatMetrics, humanizeError, type FlatMetrics, type LivePlayer } from "../lib/api";

function HostRow({ label, value, sub }: { label: string; value: number | null | undefined; sub?: string }) {
  return (
    <div>
      <div className="mb-1.5 flex items-baseline justify-between text-[12px]">
        <span className="text-fg-3">{label}</span>
        <span className="text-fg-2 tabular">
          {value != null ? `${Math.round(value)}%` : "—"}
          {sub && <span className="ml-1.5 text-fg-3">{sub}</span>}
        </span>
      </div>
      <Meter value={value} />
    </div>
  );
}

export function ServerOverviewPage() {
  const { setFlash, detail, refresh } = useOutletContext<ServerOutlet>();
  const [metrics, setMetrics] = useState<FlatMetrics>({});
  const [lines, setLines] = useState<string[]>([]);
  const [consoleLoaded, setConsoleLoaded] = useState(false);
  const [cmd, setCmd] = useState("");
  const [activeWorld, setActiveWorld] = useState<string | null>(null);
  const serverId = detail?.server.server_id || "";

  const loadConsole = useCallback(async () => {
    if (!serverId) return;
    const [m, cons] = await Promise.all([cultApi.metrics().catch(() => null), cultApi.consoleRead(serverId, 120).catch(() => null)]);
    setMetrics(flatMetrics(m));
    setLines((cons?.data?.lines || []).map(lineText).filter(Boolean));
    setConsoleLoaded(true);
  }, [serverId]);

  useEffect(() => {
    loadConsole().catch(() => undefined);
    const t = setInterval(() => loadConsole().catch(() => undefined), 4000);
    return () => clearInterval(t);
  }, [loadConsole]);

  useEffect(() => {
    if (!serverId) return;
    let alive = true;
    cultApi
      .configGet(serverId)
      .then((res) => alive && setActiveWorld(res.active_world || res.properties?.["level-name"] || null))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [serverId]);

  async function sendCmd(command: string) {
    if (!command || !serverId) return;
    try {
      await cultApi.consoleSend(serverId, command);
      setCmd("");
      await Promise.all([loadConsole(), refresh()]);
    } catch (err) {
      setFlash({ msg: humanizeError(err), ok: false });
    }
  }

  if (!detail?.server) return null;
  const { server, join, mod_count } = detail;
  const players = detail.players || [];

  return (
    <div className="grid items-start gap-5 min-[1200px]:grid-cols-[minmax(0,1fr)_360px]">
      <div className="min-w-0 space-y-5">
        <Panel
          title="Console"
          meta="last 120 lines"
          flush
          actions={
            <Link to={`/servers/${serverId}/console`} className="text-[12px] font-medium !text-fg-3 hover:!text-fg">
              Open console
            </Link>
          }
        >
          <div className="flex h-[340px] flex-col p-3">
            <ConsoleLog lines={lines} empty={consoleLoaded ? "No output yet. Start the server to see its log." : "Loading…"} />
            <div className="mt-3">
              <ConsoleInput gate="POST /v1/servers/{id}/console" value={cmd} onChange={setCmd} onSubmit={sendCmd} />
            </div>
          </div>
        </Panel>

        <Panel
          title="Players online"
          meta={players.length ? String(players.length) : undefined}
          flush
          actions={
            <Link to={`/servers/${serverId}/admin`} className="text-[12px] font-medium !text-fg-3 hover:!text-fg">
              Manage
            </Link>
          }
        >
          <DataTable<LivePlayer>
            bare
            label="Players"
            rows={players}
            rowKey={(p) => p.minecraft_uuid || p.uuid || p.minecraft_name || p.name || "?"}
            empty={{ title: "Nobody online", body: "Players show here while the server runs." }}
            columns={[
              { id: "name", header: "Player", sort: (p) => p.minecraft_name || p.name, cell: (p) => <span className="font-medium text-fg">{p.minecraft_name || p.name || "?"}</span> },
              { id: "uuid", header: "UUID", cell: (p) => <CopyText value={p.minecraft_uuid || p.uuid || ""} /> },
              { id: "joined", header: "Joined", width: 120, align: "right", sort: (p) => p.joined_at, cell: (p) => <RelTime at={p.joined_at} /> },
            ]}
          />
        </Panel>
      </div>

      <div className="space-y-5">
        <JoinCard join={join} port={server.port} onCopied={(ok) => setFlash({ msg: ok ? "Address copied" : "Copy failed", ok })} />
        <Panel title="Details">
          <KeyValues
            rows={[
              ["Loader", server.loader || "—"],
              ["Minecraft", server.minecraft_version || "—"],
              ["World", activeWorld ? <span className="font-mono text-[11.5px]">{activeWorld}</span> : "—"],
              ["Mods", mod_count ?? "—"],
              ["Start with agent", server.auto_start ? "Yes" : "No"],
              ["Restart on crash", server.auto_restart ? "Yes" : "No"],
              ["Folder", <span className="select-text break-all font-mono text-[11px] text-fg-2">{server.path}</span>],
            ]}
          />
        </Panel>
        <Panel title="Host load">
          <div className="space-y-3">
            <HostRow label="CPU" value={metrics.cpu_percent} />
            <HostRow label="Memory" value={metrics.memory_percent} sub={metrics.memory_used_gb != null ? `${metrics.memory_used_gb} / ${metrics.memory_total_gb} GB` : undefined} />
            <HostRow label="Disk" value={metrics.disk_percent} />
          </div>
        </Panel>
      </div>
    </div>
  );
}
