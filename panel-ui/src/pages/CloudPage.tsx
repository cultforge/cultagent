import { useCallback, useEffect, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { LogIn, RefreshCw } from "lucide-react";
import { Button } from "../components/Button";
import { CopyText } from "../components/CopyText";
import { DataTable } from "../components/DataTable";
import { Callout, ErrorState, KeyValues, Panel, SkeletonBar, StatusPill } from "../components/kit";
import { PageHeader } from "../components/PageHeader";
import type { ShellOutlet } from "../components/Shell";
import { cultApi, humanizeError, type CloudManifestResponse, type CloudServiceHealth } from "../lib/api";

type Identity = {
  registered?: boolean;
  status?: string;
  cloud_node_id?: string | null;
  node_id?: string | null;
  owner_account_id?: string | null;
  guild_id?: string | null;
  display_name?: string | null;
};

type CloudInfo = {
  api_base?: string;
  poll_interval_seconds?: number;
  realtime_enabled?: boolean;
  transport?: { mode?: string; connected?: boolean; ws_path?: string };
};

type UpdateInfo = {
  state?: string;
  message?: string;
  current?: string;
  latest?: string | null;
  auto?: boolean;
  check_interval_hours?: number;
  checked_at?: number;
};

const WORKERS = ["api", "auth", "guilds", "invite"] as const;

export function CloudPage() {
  const { setFlash } = useOutletContext<ShellOutlet>();
  const [status, setStatus] = useState<{ identity: Identity; cloud: CloudInfo; update: UpdateInfo } | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [services, setServices] = useState<Record<string, CloudServiceHealth> | null>(null);
  const [manifest, setManifest] = useState<CloudManifestResponse | null>(null);
  const [updateOut, setUpdateOut] = useState("");
  const [busy, setBusy] = useState(false);

  // Identity is local and instant; worker checks can take seconds when the cloud is unreachable,
  // so each part fills in on its own.
  const refresh = useCallback(() => {
    setServices(null);
    setManifest(null);
    cultApi
      .status()
      .then((s) => {
        setStatus({ identity: (s.identity as Identity) || {}, cloud: (s.cloud as CloudInfo) || {}, update: (s.update as UpdateInfo) || {} });
        setStatusError(null);
      })
      .catch((e) => setStatusError(humanizeError(e)));
    cultApi
      .cloudHealth()
      .then((h) => setServices(h.services || {}))
      .catch(() => setServices({}));
    cultApi
      .cloudManifest()
      .then(setManifest)
      .catch((e) => setManifest({ ok: false, error: humanizeError(e), required_ok: false }));
  }, []);

  useEffect(refresh, [refresh]);

  async function runUpdateCheck() {
    setBusy(true);
    setUpdateOut("");
    try {
      const res = await cultApi.command("node.update.check");
      setUpdateOut(JSON.stringify(res.data || res, null, 2));
    } catch (e) {
      setUpdateOut(humanizeError(e));
    } finally {
      setBusy(false);
    }
  }

  const update = status?.update ?? {};
  const identity = status?.identity ?? {};
  const cloud = status?.cloud ?? {};
  const transport = cloud.transport || {};
  const wsLive = transport.mode === "websocket" && transport.connected;
  const bases: Record<string, string | null | undefined> = manifest?.services || { api: cloud.api_base };

  return (
    <>
      <PageHeader
        title="Cloud link"
        subtitle="How this agent talks to CultForge: identity, guild, and the api, auth, guilds and invite workers."
        actions={
          <Button icon={<RefreshCw />} onClick={refresh}>
            Refresh
          </Button>
        }
      />
      <div className="space-y-5">
        {status && !identity.registered && (
          <Callout
            tone="info"
            icon={<LogIn />}
            title="Not linked to CultForge"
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
            Run <code className="text-fg-2">cf-agent login</code> on this machine. It signs in through auth.cultforge.com in your browser and approves this device. Never paste tokens here.
          </Callout>
        )}

        <div className="grid gap-5 min-[1200px]:grid-cols-2">
          <Panel title="Identity">
            {statusError && !status ? (
              <ErrorState what="identity" error={statusError} onRetry={refresh} className="py-4" />
            ) : !status ? (
              <div className="space-y-3">
                <SkeletonBar width="60%" />
                <SkeletonBar width="40%" />
              </div>
            ) : (
              <KeyValues
                rows={[
                  ["Status", identity.registered ? <StatusPill tone="ok">Linked</StatusPill> : <StatusPill tone="warn">{identity.status ? identity.status.replace(/_/g, " ") : "Not linked"}</StatusPill>],
                  ["Node", <CopyText value={identity.cloud_node_id || identity.node_id || ""} />],
                  ["Owner", identity.owner_account_id ? <CopyText value={identity.owner_account_id} /> : <span className="text-fg-3">None</span>],
                  ["Guild", identity.guild_id ? <CopyText value={identity.guild_id} /> : <span className="text-fg-3">None</span>],
                  [
                    "Transport",
                    wsLive ? (
                      <span className="inline-flex items-center gap-2">
                        <StatusPill tone="ok">WebSocket</StatusPill>
                        <span className="font-mono text-[11px] text-fg-3">{transport.ws_path || ""}</span>
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-2">
                        <StatusPill>HTTPS poll</StatusPill>
                        <span className="text-[12px] text-fg-3">every {cloud.poll_interval_seconds ?? "—"} s</span>
                      </span>
                    ),
                  ],
                ]}
              />
            )}
          </Panel>

          <Panel title="API manifest" meta={manifest?.required_ok != null && !manifest.error ? (manifest.required_ok ? "required routes present" : "missing required routes") : undefined}>
            {!manifest ? (
              <div className="space-y-3">
                <SkeletonBar width="70%" />
                <SkeletonBar width="50%" />
              </div>
            ) : (
              <>
                {manifest.error && <p className="m-0 mb-3 text-[12.5px] text-bad">{manifest.error}</p>}
                <KeyValues
                  rows={[
                    ["API base", <span className="font-mono text-[11.5px] text-fg-2">{manifest.api_base || cloud.api_base || "—"}</span>],
                    ["Build", <span className="font-mono text-[11.5px] text-fg-2">{manifest.build_id || "—"}</span>],
                    ["Agent routes", manifest.agent_route_count ?? "—"],
                    ["Realtime", manifest.realtime_ws ? <span className="font-mono text-[11.5px] text-fg-2">{manifest.realtime_ws}</span> : manifest.realtime_ready ? "Ready" : "—"],
                  ]}
                />
                {!!manifest.missing_required?.length && <div className="mt-3 font-mono text-[11px] text-bad">Missing: {manifest.missing_required.join(", ")}</div>}
                {manifest.note && <p className="m-0 mt-3 text-[12px] text-fg-3">{manifest.note}</p>}
              </>
            )}
          </Panel>
        </div>

        <Panel title="Workers" flush>
          <DataTable<{ name: string; info?: CloudServiceHealth }>
            bare
            label="Workers"
            rows={WORKERS.map((name) => ({ name, info: services?.[name] }))}
            rowKey={(r) => r.name}
            columns={[
              { id: "name", header: "Worker", width: 140, cell: (r) => <span className="font-medium capitalize text-fg">{r.name}</span> },
              { id: "state", header: "State", width: 120, cell: (r) => (services == null ? <SkeletonBar width={60} /> : r.info == null ? <StatusPill>Unknown</StatusPill> : r.info.ok ? <StatusPill tone="ok">Up</StatusPill> : <StatusPill tone="bad">Down</StatusPill>) },
              { id: "base", header: "Base URL", cell: (r) => <span className="font-mono text-[11.5px]">{r.info?.base || bases[r.name] || "—"}</span> },
              { id: "detail", header: "Detail", cell: (r) => <span className={r.info?.error ? "text-bad" : "text-fg-3"}>{r.info?.error || (r.info?.status_code != null ? `HTTP ${r.info.status_code}` : "")}</span> },
            ]}
          />
        </Panel>

        <Panel
          title="Agent updates"
          meta={update.auto === false ? "automatic updates off" : `automatic, every ${update.check_interval_hours ?? 6} h`}
          actions={
            <Button gate="node.update.check" size="sm" loading={busy} onClick={runUpdateCheck}>
              Check for updates
            </Button>
          }
        >
          <KeyValues
            className="mb-3"
            rows={[
              ["Version", update.current || "—"],
              ["Latest", update.latest || "—"],
              ["State", <span className={update.state === "failed" ? "text-bad" : update.state === "pending" ? "text-warn" : undefined}>{update.message || update.state || "—"}</span>],
              ["Last check", update.checked_at ? new Date(update.checked_at * 1000).toLocaleString() : "—"],
            ]}
          />
          {updateOut && (
            <pre className="m-0 max-h-[240px] overflow-auto whitespace-pre-wrap rounded-md border border-line bg-void p-3 font-mono text-[11.5px] text-fg-2">{updateOut}</pre>
          )}
        </Panel>
      </div>
    </>
  );
}
