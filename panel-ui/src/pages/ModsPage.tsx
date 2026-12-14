import { useCallback, useEffect, useMemo, useState } from "react";
import { useOutletContext, useParams } from "react-router-dom";
import { Wrench } from "lucide-react";
import { Button } from "../components/Button";
import { DataTable } from "../components/DataTable";
import { SearchField, StatusPill, Toolbar } from "../components/kit";
import type { ServerOutlet } from "../layouts/ServerLayout";
import { cultApi, humanizeError, type ModItem } from "../lib/api";

export function ModsPage() {
  const { serverId = "" } = useParams();
  const { setFlash } = useOutletContext<ServerOutlet>();
  const [mods, setMods] = useState<ModItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [resolving, setResolving] = useState(false);
  const [query, setQuery] = useState("");
  const [error, setError] = useState<string | null>(null);

  const loadMods = useCallback(async () => {
    const res = await cultApi.mods(serverId);
    const list = res.data?.mods || res.mods || [];
    setMods(Array.isArray(list) ? list : []);
    setError(null);
  }, [serverId]);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        await loadMods();
      } catch (e) {
        if (alive) setError(humanizeError(e));
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => {
      alive = false;
    };
  }, [loadMods, setFlash]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return mods;
    return mods.filter((m) => {
      const name = String(m.name || m.file || m.filename || "");
      return name.toLowerCase().includes(q);
    });
  }, [mods, query]);

  async function resolveDeps() {
    if (!serverId || resolving) return;
    setResolving(true);
    try {
      const res = await cultApi.command("server.mods.resolve", {}, serverId);
      const data = (res.data || res) as {
        added_count?: number;
        disabled_count?: number;
        failed?: unknown[];
        errors?: unknown[];
        ok?: boolean;
      };
      const added = Number(data.added_count || 0);
      const disabled = Number(data.disabled_count || 0);
      const failed = Array.isArray(data.failed) ? data.failed.length : 0;
      const errors = Array.isArray(data.errors) ? data.errors.length : 0;
      const ok = data.ok !== false && failed === 0 && errors === 0;
      setFlash({
        msg: ok
          ? `Resolved dependencies — added ${added} libraries, disabled ${disabled} client-only jars. Restart the Minecraft server.`
          : `Resolve finished with gaps — added ${added}, disabled ${disabled}, ${failed + errors} failed. Check logs, then retry.`,
        ok,
      });
      await loadMods();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setResolving(false);
    }
  }

  return (
    <div className="space-y-3">
      <Toolbar>
        <SearchField value={query} onChange={setQuery} placeholder="Filter mods" />
        <span className="text-[12px] text-fg-3">{mods.length} jars in the mods folder</span>
        <div className="flex-1" />
        <Button gate="server.mods.resolve" variant="primary" icon={<Wrench />} loading={resolving} disabled={loading} onClick={() => void resolveDeps()} title="Reads the latest Forge crash report or latest.log (mod X requires Y) and installs those libraries from Modrinth.">
          Resolve dependencies
        </Button>
      </Toolbar>
      <DataTable<ModItem>
        label="Mods"
        rows={filtered}
        loading={loading}
        error={error}
        onRetry={() => loadMods().catch((e) => setError(humanizeError(e)))}
        rowKey={(m) => String(m.file || m.filename || m.name)}
        defaultSort={{ id: "name", dir: "asc" }}
        pageSize={100}
        empty={mods.length ? { title: "No mods match", body: "Clear the filter." } : { title: "No mods installed", body: "Deploy a guild build, or drop jars into the mods folder under Files." }}
        columns={[
          { id: "name", header: "Mod", sort: (m) => String(m.name || m.file || m.filename || ""), cell: (m) => <span className="truncate font-medium text-fg">{String(m.name || m.file || m.filename)}</span> },
          { id: "slug", header: "Project", width: 200, sort: (m) => String(m.slug ?? ""), cell: (m) => <span className="truncate text-fg-3">{m.slug ? String(m.slug) : "—"}</span> },
          { id: "version", header: "Version", width: 160, cell: (m) => <span className="truncate font-mono text-[11.5px]">{m.version_number ? String(m.version_number) : "—"}</span> },
          { id: "state", header: "State", width: 150, sort: (m) => (m.enabled === false ? 1 : 0), cell: (m) => (m.enabled === false ? <StatusPill>Disabled, client-only</StatusPill> : <StatusPill tone="ok">Installed</StatusPill>) },
        ]}
      />
    </div>
  );
}
