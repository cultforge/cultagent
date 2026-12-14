import { useCallback, useEffect, useState } from "react";
import { useOutletContext, useParams } from "react-router-dom";
import { Archive } from "lucide-react";
import { Button } from "../components/Button";
import { DataTable } from "../components/DataTable";
import { RelTime, Toolbar } from "../components/kit";
import type { ServerOutlet } from "../layouts/ServerLayout";
import { cultApi, humanizeError, type BackupItem } from "../lib/api";

export function fmtSize(n?: number | null) {
  if (n == null) return "—";
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(2)} GB`;
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

export function BackupsPage() {
  const { serverId = "" } = useParams();
  const { setFlash } = useOutletContext<ServerOutlet>();
  const [items, setItems] = useState<BackupItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await cultApi.backups(serverId);
      setItems(res.backups || []);
      setError(null);
    } catch (e) {
      setError(humanizeError(e));
    } finally {
      setLoading(false);
    }
  }, [serverId]);

  useEffect(() => {
    load();
  }, [load]);

  async function create() {
    setBusy(true);
    try {
      await cultApi.backupCreate(serverId);
      setFlash({ msg: "Backup created", ok: true });
      await load();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setBusy(false);
    }
  }

  const total = items.reduce((n, b) => n + (b.size || 0), 0);

  return (
    <div className="space-y-3">
      <Toolbar>
        <span className="text-[12.5px] text-fg-3">
          Zip snapshots of the server folder{items.length ? ` · ${items.length} kept · ${fmtSize(total)}` : ""}
        </span>
        <div className="flex-1" />
        <Button gate="POST /v1/servers/{id}/backups" variant="primary" icon={<Archive />} loading={busy} onClick={create}>
          Create backup
        </Button>
      </Toolbar>
      <DataTable<BackupItem>
        label="Backups"
        rows={items}
        loading={loading}
        error={error}
        onRetry={load}
        rowKey={(b) => b.path || b.name}
        defaultSort={{ id: "mtime", dir: "desc" }}
        empty={{ title: "No backups yet", body: "Create one before risky changes like mod updates or world edits." }}
        columns={[
          { id: "name", header: "Archive", sort: (b) => b.name, cell: (b) => <span className="font-mono text-[11.5px] text-fg">{b.name}</span> },
          { id: "size", header: "Size", width: 110, align: "right", sort: (b) => b.size ?? 0, cell: (b) => <span className="tabular">{fmtSize(b.size)}</span> },
          { id: "mtime", header: "Created", width: 140, align: "right", sort: (b) => (b.mtime ? Date.parse(b.mtime) || Number(b.mtime) : 0), cell: (b) => <RelTime at={b.mtime && /^\d+(\.\d+)?$/.test(String(b.mtime)) ? Number(b.mtime) : b.mtime} /> },
          { id: "path", header: "Location", cell: (b) => <span className="select-text truncate font-mono text-[11px] text-fg-3" title={b.path}>{b.path}</span> },
        ]}
      />
    </div>
  );
}
