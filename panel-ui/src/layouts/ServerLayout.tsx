import { useCallback, useEffect, useState } from "react";
import { Outlet, useOutletContext, useParams } from "react-router-dom";
import { Play, RotateCw, Square } from "lucide-react";
import { cultApi, humanizeError, normalizeState, type ServerDetail } from "../lib/api";
import type { ShellOutlet } from "../components/Shell";
import { ScopeBadge } from "../components/ScopeBadge";
import { Button } from "../components/Button";
import { CopyText } from "../components/CopyText";
import { ErrorState, RouteTabs, SkeletonBar } from "../components/kit";
import { StatusChip } from "../components/Status";
import { runServerAction } from "../lib/actionLatency";
import { formatUptime, isRunning, SERVER_TABS } from "../lib/servers";

export type ServerOutlet = ShellOutlet & {
  detail: ServerDetail | null;
  refresh: () => Promise<void>;
  busy: boolean;
  setBusy: (v: boolean) => void;
};

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <span className="inline-flex items-baseline gap-1.5 whitespace-nowrap">
      <span className="text-fg-3">{label}</span>
      <span className="text-fg-2 tabular">{children}</span>
    </span>
  );
}

export function ServerLayout() {
  const { serverId = "" } = useParams();
  const { setFlash } = useOutletContext<ShellOutlet>();
  const [detail, setDetail] = useState<ServerDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const d = await cultApi.server(serverId);
    setDetail(d);
    setError(null);
  }, [serverId]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setDetail(null);
    (async () => {
      try {
        await refresh();
      } catch (e) {
        if (alive) setError(humanizeError(e));
      } finally {
        if (alive) setLoading(false);
      }
    })();
    const t = setInterval(() => {
      refresh().catch(() => undefined);
    }, 5000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [refresh]);

  async function act(action: "start" | "stop" | "restart") {
    setBusy(true);
    try {
      await runServerAction(action, () => cultApi.action(serverId, action));
      setFlash({ msg: action === "start" ? "Starting…" : action === "stop" ? "Stopping…" : "Restarting…", ok: true });
      await refresh();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setBusy(false);
    }
  }

  async function acceptEulaAndStart() {
    setBusy(true);
    try {
      await cultApi.acceptEula(serverId, true);
      setFlash({ msg: "EULA accepted. Starting…", ok: true });
      await refresh();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setBusy(false);
    }
  }

  if (loading && !detail) {
    return (
      <div className="-mx-6 -mt-5 border-b border-line px-6 py-5" aria-busy>
        <SkeletonBar width={220} className="h-4" />
        <SkeletonBar width={360} className="mt-3" />
      </div>
    );
  }
  if (!detail?.server) {
    return (
      <div className="rounded-lg border border-line">
        <ErrorState what="this server" error={error ?? "No server with this id on this agent."} onRetry={() => refresh().catch((e) => setError(humanizeError(e)))} />
      </div>
    );
  }

  const { server, status, join, uptime_label, mod_count } = detail;
  const state = normalizeState(status.state);
  const running = isRunning(state);

  return (
    <>
      <div className="-mx-6 -mt-5 mb-5 border-b border-line px-6 pt-5">
        <div className="flex items-start justify-between gap-6">
          <div className="min-w-0">
            <div className="flex min-w-0 flex-wrap items-center gap-2.5">
              <h1 className="m-0 truncate text-[18px] font-semibold tracking-[-0.01em] text-fg">{server.name}</h1>
              <StatusChip state={state} />
              <ScopeBadge server={server} detailed />
            </div>
            <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px]">
              <CopyText value={server.server_id} />
              <Fact label="Type">
                {server.loader || "—"}
                {server.minecraft_version ? ` ${server.minecraft_version}` : ""}
              </Fact>
              <Fact label="Port">
                {server.port}
                {join?.provider ? ` · ${join.provider}` : ""}
              </Fact>
              <Fact label="Players">
                {status.players ?? 0}
                {status.max_players != null ? ` / ${status.max_players}` : ""}
              </Fact>
              <Fact label="Uptime">{running ? uptime_label || formatUptime(status.uptime_seconds) : "—"}</Fact>
              {mod_count != null && <Fact label="Mods">{mod_count}</Fact>}
              {status.pid != null && <Fact label="PID">{status.pid}</Fact>}
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {running ? (
              <>
                <Button gate="POST /v1/servers/{id}/restart" size="md" icon={<RotateCw />} disabled={busy} onClick={() => act("restart")}>
                  Restart
                </Button>
                <Button gate="POST /v1/servers/{id}/stop" size="md" variant="danger" icon={<Square />} disabled={busy} onClick={() => act("stop")}>
                  Stop
                </Button>
              </>
            ) : (
              <Button gate="POST /v1/servers/{id}/start" size="md" variant="primary" icon={<Play />} loading={busy} onClick={() => act("start")}>
                Start
              </Button>
            )}
          </div>
        </div>
        {detail.eula && !detail.eula.accepted && !running && (
          <div role="alert" className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-md border border-warn/30 bg-warn/10 px-3 py-2 text-[13px]">
            <span className="text-fg-2">
              Minecraft won't start until you accept Mojang's{" "}
              <a href={detail.eula.url} target="_blank" rel="noreferrer" className="text-fg underline">
                Minecraft EULA
              </a>
              .
            </span>
            <Button size="md" variant="primary" loading={busy} onClick={acceptEulaAndStart}>
              Accept and start
            </Button>
          </div>
        )}
        <RouteTabs className="mt-3" tabs={SERVER_TABS.map((t) => ({ to: t.path(serverId), label: t.label, end: t.id === "overview" }))} />
      </div>

      <Outlet context={{ setFlash, detail, refresh, busy, setBusy } as ServerOutlet} />
    </>
  );
}
