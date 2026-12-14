import type { ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { Play, Square } from "lucide-react";
import { normalizeState } from "../lib/api";
import { formatUptime, isRunning, type FleetRow } from "../lib/servers";
import { Button } from "./Button";
import { DataTable, type Column } from "./DataTable";
import { EntityCell } from "./kit";
import { ScopeBadge } from "./ScopeBadge";
import { StatusChip, stateTone } from "./Status";

type Props = {
  rows: FleetRow[];
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  busyId?: string | null;
  onAction: (id: string, action: "start" | "stop" | "restart") => void;
  empty?: { title: string; body?: ReactNode; action?: ReactNode };
  bare?: boolean;
  /** Fewer columns, for the dashboard panel. */
  compact?: boolean;
};

const HIDE_COMPACT = new Set(["scope", "uptime"]);

/** The local fleet as a table: status, scope, players, uptime, port, start/stop. */
export function FleetTable({ rows, loading, error, onRetry, busyId, onAction, empty, bare, compact }: Props) {
  const navigate = useNavigate();
  return (
    <DataTable
      label="Servers"
      rows={rows}
      loading={loading}
      error={error}
      onRetry={onRetry}
      bare={bare}
      rowKey={(r) => r.server.server_id}
      onRowClick={(r) => navigate(`/servers/${r.server.server_id}`)}
      rowTone={(r) => (stateTone(r.status.state) === "bad" ? "bad" : undefined)}
      empty={empty ?? { title: "No servers on this agent yet" }}
      columns={([
        {
          id: "name",
          header: "Server",
          sort: (r) => r.server.name,
          cell: (r) => <EntityCell title={r.server.name} sub={<span className="font-mono">{r.server.server_id}</span>} />,
        },
        { id: "status", header: "Status", width: 110, sort: (r) => normalizeState(r.status.state), cell: (r) => <StatusChip state={r.status.state} /> },
        { id: "scope", header: "Source", width: 120, cell: (r) => <ScopeBadge server={r.server} /> },
        {
          id: "type",
          header: "Type",
          width: 140,
          sort: (r) => `${r.server.loader} ${r.server.minecraft_version}`,
          cell: (r) => (
            <span className="truncate">
              {r.server.loader || "—"} <span className="text-fg-3">{r.server.minecraft_version || ""}</span>
            </span>
          ),
        },
        {
          id: "players",
          header: "Players",
          width: 90,
          align: "right",
          sort: (r) => Number(r.status.players || 0),
          cell: (r) => (
            <span className="tabular">
              {r.status.players ?? 0}
              {r.status.max_players != null && <span className="text-fg-3"> / {r.status.max_players}</span>}
            </span>
          ),
        },
        { id: "uptime", header: "Uptime", width: 100, align: "right", sort: (r) => (isRunning(r.status.state) ? Number(r.status.uptime_seconds || 0) : -1), cell: (r) => <span className="tabular">{isRunning(r.status.state) ? formatUptime(r.status.uptime_seconds) : "—"}</span> },
        { id: "port", header: "Port", width: 80, align: "right", sort: (r) => r.server.port, cell: (r) => <span className="font-mono text-[11.5px]">{r.server.port}</span> },
        {
          id: "actions",
          header: "",
          width: 96,
          align: "right",
          cell: (r) => {
            const id = r.server.server_id;
            const busy = busyId === id;
            return (
              <span onClick={(e) => e.stopPropagation()} className="inline-flex">
                {isRunning(r.status.state) ? (
                  <Button gate="POST /v1/servers/{id}/stop" size="sm" variant="ghost" icon={<Square />} loading={busy} onClick={() => onAction(id, "stop")}>
                    Stop
                  </Button>
                ) : (
                  <Button gate="POST /v1/servers/{id}/start" size="sm" variant="ghost" icon={<Play />} loading={busy} onClick={() => onAction(id, "start")}>
                    Start
                  </Button>
                )}
              </span>
            );
          },
        },
      ] as Column<FleetRow>[]).filter((c) => !compact || !HIDE_COMPACT.has(c.id))}
    />
  );
}
