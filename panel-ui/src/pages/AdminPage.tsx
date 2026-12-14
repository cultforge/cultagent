import { useState } from "react";
import { useOutletContext, useParams } from "react-router-dom";
import { Play, RotateCw, Square } from "lucide-react";
import { Button } from "../components/Button";
import { CopyText } from "../components/CopyText";
import { DataTable } from "../components/DataTable";
import { KeyValues, Panel, RelTime } from "../components/kit";
import { isRunning } from "../lib/servers";
import { StatusChip } from "../components/Status";
import type { ServerOutlet } from "../layouts/ServerLayout";
import { cultApi, humanizeError, type LivePlayer } from "../lib/api";
import { runServerAction } from "../lib/actionLatency";

export function AdminPage() {
  const { serverId = "" } = useParams();
  const { setFlash, detail, refresh, busy, setBusy } = useOutletContext<ServerOutlet>();
  const [eulaBusy, setEulaBusy] = useState(false);
  const [playerBusy, setPlayerBusy] = useState<string | null>(null);
  const server = detail?.server;
  const status = detail?.status;
  const players: LivePlayer[] = detail?.players || [];

  async function act(action: "start" | "stop" | "restart") {
    setBusy(true);
    try {
      await runServerAction(action, () => cultApi.action(serverId, action));
      setFlash({
        msg: action === "start" ? "Starting…" : `${action} requested`,
        ok: true,
      });
      await refresh();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setBusy(false);
    }
  }

  async function acceptEula() {
    setEulaBusy(true);
    try {
      await cultApi.acceptEula(serverId);
      setFlash({ msg: "EULA accepted", ok: true });
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setEulaBusy(false);
    }
  }

  async function playerAction(kind: "kick" | "ban", name: string) {
    setPlayerBusy(`${kind}:${name}`);
    try {
      const cmd = kind === "kick" ? `kick ${name}` : `ban ${name}`;
      await cultApi.consoleSend(serverId, cmd);
      setFlash({ msg: `${kind} ${name}`, ok: true });
      await refresh();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setPlayerBusy(null);
    }
  }

  if (!server || !status) return null;

  const launch =
    server.execution_command ||
    `java ${server.jvm_args || "-Xms1G -Xmx2G"} -jar ${server.executable || "server.jar"} nogui`;

  const running = isRunning(status.state);

  return (
    <div className="space-y-5">
      <Panel title="Power" meta={<StatusChip state={status.state} />}>
        <div className="flex flex-wrap items-center gap-2">
          <Button gate="POST /v1/servers/{id}/start" variant="primary" icon={<Play />} disabled={busy || running} onClick={() => act("start")}>
            Start
          </Button>
          <Button gate="POST /v1/servers/{id}/restart" icon={<RotateCw />} disabled={busy || !running} onClick={() => act("restart")}>
            Restart
          </Button>
          <Button gate="POST /v1/servers/{id}/stop" variant="danger" icon={<Square />} disabled={busy || !running} onClick={() => act("stop")}>
            Stop
          </Button>
          <span className="mx-1 h-5 w-px bg-line" />
          <Button gate="POST /v1/servers/{id}/eula" variant="ghost" loading={eulaBusy} onClick={acceptEula} title="I have read Mojang's Minecraft EULA (aka.ms/MinecraftEULA) and accept it. Writes eula=true and records who accepted.">
            Accept Minecraft EULA
          </Button>
          <span className="ml-auto text-[11.5px] text-fg-3">Stop and restart wait half a second so a mis-click can be caught.</span>
        </div>
      </Panel>

      <Panel title="Players online" meta={players.length ? String(players.length) : undefined} flush>
        <DataTable<LivePlayer>
          bare
          label="Players"
          rows={players}
          rowKey={(p) => p.minecraft_uuid || p.uuid || p.minecraft_name || p.name || "?"}
          empty={{ title: "Nobody online", body: "Kick and ban appear here while players are connected. They run through the server console." }}
          columns={[
            { id: "name", header: "Player", sort: (p) => p.minecraft_name || p.name, cell: (p) => <span className="font-medium text-fg">{p.minecraft_name || p.name || "?"}</span> },
            { id: "uuid", header: "UUID", cell: (p) => <CopyText value={p.minecraft_uuid || p.uuid || ""} /> },
            { id: "deaths", header: "Deaths", width: 80, align: "right", cell: (p) => <span className="tabular">{p.session_stats?.deaths ?? "—"}</span> },
            { id: "joined", header: "Joined", width: 110, align: "right", cell: (p) => <RelTime at={p.joined_at} /> },
            {
              id: "act",
              header: "",
              width: 140,
              align: "right",
              cell: (p) => {
                const name = p.minecraft_name || p.name || "?";
                return (
                  <span className="inline-flex gap-1">
                    <Button gate="POST /v1/servers/{id}/console" size="sm" variant="ghost" disabled={playerBusy != null} onClick={() => playerAction("kick", name)}>
                      Kick
                    </Button>
                    <Button gate="POST /v1/servers/{id}/console" size="sm" variant="ghost" className="!text-bad" disabled={playerBusy != null} onClick={() => window.confirm(`Ban ${name}?`) && playerAction("ban", name)}>
                      Ban
                    </Button>
                  </span>
                );
              },
            },
          ]}
        />
      </Panel>

      <Panel title="Launch">
        <KeyValues
          rows={[
            ["Command", <code className="select-text break-all font-mono text-[11.5px] text-fg-2">{launch}</code>],
            ["Port", <span className="font-mono text-[11.5px]">{server.port}</span>],
            ["Folder", <span className="select-text break-all font-mono text-[11.5px] text-fg-2">{server.path}</span>],
            ["Start with agent", server.auto_start ? "Yes" : "No"],
            ["Restart on crash", server.auto_restart ? "Yes" : "No"],
          ]}
        />
      </Panel>
    </div>
  );
}
