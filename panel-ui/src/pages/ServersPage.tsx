import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { Plus } from "lucide-react";
import { Button } from "../components/Button";
import { FleetTable } from "../components/FleetTable";
import { FilterChip, SearchField, Toolbar } from "../components/kit";
import { PageHeader } from "../components/PageHeader";
import type { ShellOutlet } from "../components/Shell";
import { useFleet } from "../hooks/useFleet";
import { cultApi, humanizeError, normalizeState } from "../lib/api";
import { fleetStats, isCrashed, isRunning } from "../lib/servers";

type Filter = "all" | "online" | "offline" | "crashed";

export function ServersPage() {
  const { setFlash } = useOutletContext<ShellOutlet>();
  const { rows, loading, error, refresh } = useFleet(10000);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const stats = fleetStats(rows);

  async function act(id: string, action: "start" | "stop" | "restart") {
    setBusyId(id);
    try {
      await cultApi.action(id, action);
      setFlash({ msg: action === "start" ? "Starting…" : action === "stop" ? "Stopping…" : "Restarting…", ok: true });
      await refresh();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setBusyId(null);
    }
  }

  const needle = q.trim().toLowerCase();
  const shown = rows.filter((r) => {
    const s = normalizeState(r.status.state);
    if (filter === "online" && !isRunning(s)) return false;
    if (filter === "crashed" && !isCrashed(s)) return false;
    if (filter === "offline" && (isRunning(s) || isCrashed(s))) return false;
    if (!needle) return true;
    return [r.server.name, r.server.server_id, r.server.loader, r.server.minecraft_version, String(r.server.port)].some((v) => String(v ?? "").toLowerCase().includes(needle));
  });

  return (
    <>
      <PageHeader
        title="Servers"
        meta={rows.length ? <span className="font-mono text-[12px] text-fg-3 tabular">{rows.length}</span> : null}
        subtitle="Minecraft servers this agent runs. Open a row for its console, files, mods, backups and settings."
        actions={
          <Button variant="primary" icon={<Plus />} href="/panel/servers/new">
            New server
          </Button>
        }
      />
      <Toolbar className="mb-3">
        <SearchField value={q} onChange={setQ} placeholder="Search name, id, loader or port" />
        <FilterChip on={filter === "all"} onClick={() => setFilter("all")} count={stats.total}>
          All
        </FilterChip>
        <FilterChip on={filter === "online"} onClick={() => setFilter("online")} count={stats.online} tone="ok">
          Online
        </FilterChip>
        <FilterChip on={filter === "offline"} onClick={() => setFilter("offline")} count={stats.offline}>
          Stopped
        </FilterChip>
        {stats.crashed > 0 && (
          <FilterChip on={filter === "crashed"} onClick={() => setFilter("crashed")} count={stats.crashed} tone="bad">
            Crashed
          </FilterChip>
        )}
      </Toolbar>
      <FleetTable
        rows={shown}
        loading={loading}
        error={error}
        onRetry={() => refresh().catch(() => undefined)}
        busyId={busyId}
        onAction={act}
        empty={
          rows.length
            ? { title: "No servers match", body: "Clear the search or pick another filter." }
            : {
                title: "No servers yet",
                body: (
                  <>
                    Create one here, deploy a guild build, or run <code className="text-fg-2">cf-agent server-clone</code>.
                  </>
                ),
                action: (
                  <Button variant="primary" icon={<Plus />} href="/panel/servers/new">
                    New server
                  </Button>
                ),
              }
        }
      />
    </>
  );
}
