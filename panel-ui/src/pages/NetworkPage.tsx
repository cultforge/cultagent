/**
 * Network: playit.gg for play-from-anywhere, or direct / LAN. The claim runs in the
 * agent (playit /claim/setup + /claim/exchange): this page shows the code and the
 * claim link, polls until it is approved on playit.gg, and the secret is stored
 * automatically. Pasting a secret stays as a fallback.
 */
import { useCallback, useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { useOutletContext } from "react-router-dom";
import { Check, Download, ExternalLink, Play, Plug, Square, Unplug } from "lucide-react";
import { Button, Spinner } from "../components/Button";
import { CopyText } from "../components/CopyText";
import { Callout, DangerRow, DangerZone, ErrorState, KeyValues, Mono, Panel, SkeletonBar, StatStrip, StatusPill, TextInput, type KitTone } from "../components/kit";
import { PageHeader } from "../components/PageHeader";
import { SettingsForm } from "../components/SettingsForm";
import type { ShellOutlet } from "../components/Shell";
import { cultApi, humanizeError, type ClaimStatus, type NetworkStatus, type SettingSpec, type SettingValues } from "../lib/api";
import { cn } from "../lib/cn";
import { useBlock } from "../lib/remote";

type Details = NonNullable<NetworkStatus["details"]> & {
  claim?: ClaimStatus;
  running?: boolean;
  auto_start?: boolean;
  target_host?: string;
  target_port?: number;
  binary_override?: string;
};

const CLAIM_TONE: Record<string, KitTone> = { claimed: "ok", rejected: "bad", expired: "warn", timeout: "warn", offline: "bad", error: "bad", cancelled: "neutral" };

/** playit options the agent stores in playit/state.json (network.use target_provider=playit). */
const PLAYIT_SPECS: SettingSpec[] = [
  { key: "target_host", group: "playit tunnel", label: "Forward to host", help: "Address playit sends players to. Keep 127.0.0.1 unless the server runs on another machine on your network.", type: "str", default: "127.0.0.1", maxlength: 253 },
  { key: "target_port", group: "playit tunnel", label: "Forward to port", help: "Port of the Minecraft server. It must match server-port in that server's server.properties.", type: "int", default: 25565, min: 1, max: 65535 },
  { key: "auto_start", group: "playit tunnel", label: "Start playit with the agent", help: "Starts the playit agent when CultAgent starts, if it is claimed.", type: "bool", default: false },
  {
    key: "binary_path",
    group: "playit tunnel",
    label: "Custom playit binary",
    help: "Use your own playit build instead of the managed v0.17.1 download. Empty uses the managed one.",
    type: "path",
    default: "",
    placeholder: "managed download",
    danger: "Must be a 0.17-style CLI build. playit 2.x builds wait for the desktop app and will not start here.",
  },
];

function Step({ n, done, title, children, active }: { n: number; done: boolean; title: string; children: ReactNode; active?: boolean }) {
  return (
    <li className="grid grid-cols-[24px_minmax(0,1fr)] gap-3 border-b border-line py-4 first:pt-0 last:border-0 last:pb-0">
      <span className={cn("mt-px grid size-6 place-items-center rounded-full border text-[11.5px] font-semibold tabular", done ? "border-ok/30 bg-ok/10 text-ok" : active ? "border-accent/50 text-accent" : "border-line-2 text-fg-3")}>
        {done ? <Check className="size-3.5" /> : n}
      </span>
      <div className="min-w-0">
        <h3 className="m-0 text-[13px] font-semibold text-fg">{title}</h3>
        <div className="mt-1 space-y-3 text-[12.5px] leading-relaxed text-fg-3">{children}</div>
      </div>
    </li>
  );
}

function mmss(s?: number) {
  if (s == null) return "";
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

const PROGRESS: { id: string; label: string }[] = [
  { id: "waiting_visit", label: "Open the link" },
  { id: "waiting_approval", label: "Approve" },
  { id: "approved", label: "Secret stored" },
];

function ClaimCard({ claim, busy, onCancel }: { claim: ClaimStatus; busy: boolean; onCancel: () => void }) {
  const at = Math.max(0, PROGRESS.findIndex((p) => p.id === claim.state));
  return (
    <div className="rounded-lg border border-accent/30 bg-ink-2 p-4">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-[11.5px] text-fg-3">Claim code</div>
          <div className="mt-1 select-text font-mono text-[22px] font-semibold tracking-[0.12em] text-fg">{claim.code}</div>
        </div>
        <div className="flex flex-wrap gap-2">
          {claim.url && (
            <Button variant="primary" href={claim.url} icon={<ExternalLink />}>
              Open claim page
            </Button>
          )}
          <Button gate="playit.claim.cancel" variant="ghost" onClick={onCancel} disabled={busy}>
            Cancel
          </Button>
        </div>
      </div>
      {claim.url && <CopyText value={claim.url} className="mt-2" />}
      <ol className="m-0 mt-4 flex list-none flex-wrap gap-x-5 gap-y-1 p-0 text-[12px]">
        {PROGRESS.map((p, i) => (
          <li key={p.id} className={cn("flex items-center gap-1.5", i < at ? "text-ok" : i === at ? "font-medium text-fg" : "text-fg-4")}>
            {i < at ? <Check className="size-3" /> : <span className={cn("size-1.5 rounded-full", i === at ? "bg-accent" : "bg-fg-4")} />}
            {p.label}
          </li>
        ))}
      </ol>
      <div className={cn("mt-3 flex items-center gap-2 text-[12px]", claim.offline ? "text-warn" : "text-fg-2")} role="status" aria-live="polite">
        <Spinner className="size-3" />
        <span className="min-w-0 flex-1">{claim.message}</span>
        {claim.seconds_left != null && <span className="font-mono text-fg-3 tabular">{mmss(claim.seconds_left)} left</span>}
      </div>
    </div>
  );
}

export function NetworkPage() {
  const { setFlash } = useOutletContext<ShellOutlet>();
  const [network, setNetwork] = useState<NetworkStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [claim, setClaim] = useState<ClaimStatus | null>(null);
  const [secret, setSecret] = useState("");
  // The secret must never be typed into a relayed panel: hide the field, not just the button.
  const secretBlocked = useBlock("playit.secret");

  const refresh = useCallback(async () => {
    try {
      const res = await cultApi.network();
      setNetwork(res.network || {});
      setError(null);
    } catch (e) {
      setError(humanizeError(e));
    }
  }, []);
  useEffect(() => {
    void refresh();
  }, [refresh]);

  // The playit block is top-level when playit is active, else under `playit`.
  const playit = (network?.active === "playit" ? network : (network?.playit as NetworkStatus | undefined)) ?? null;
  const d = (playit?.details || {}) as Details;
  const liveClaim = claim ?? d.claim ?? null;

  // Poll while a claim is waiting on playit.gg.
  const claimActive = Boolean(liveClaim?.active);
  useEffect(() => {
    if (!claimActive) return;
    let alive = true;
    const t = setInterval(async () => {
      try {
        const res = await cultApi.command("playit.claim.status");
        const next = (res.data || {}) as ClaimStatus;
        if (!alive) return;
        setClaim(next);
        if (!next.active) {
          if (next.state === "claimed") setFlash({ msg: "playit claimed. The secret is stored on this machine.", ok: true });
          else if (next.message) setFlash({ msg: next.message, ok: false });
          void refresh();
        }
      } catch {
        /* agent briefly unreachable: keep polling */
      }
    }, 2000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [claimActive, refresh, setFlash]);

  async function run(key: string, fn: () => Promise<void>) {
    setBusy(key);
    try {
      await fn();
      await refresh();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setBusy(null);
    }
  }

  async function command(name: string, params: Record<string, unknown> = {}) {
    const res = await cultApi.command(name, params);
    if (!res.ok) throw new Error(String(res.error || `${name} failed`));
    return (res.data || {}) as Record<string, unknown>;
  }

  async function startClaim(replace = false) {
    await run("claim", async () => {
      try {
        setClaim((await command("playit.claim.start", { replace })) as ClaimStatus);
      } catch (e) {
        const st = (await command("playit.claim.status").catch(() => null)) as ClaimStatus | null;
        if (st) setClaim(st);
        throw e;
      }
    });
  }

  async function saveSecret(e: FormEvent) {
    e.preventDefault();
    const value = secret.trim();
    if (!value) return setFlash({ msg: "Paste the secret key first", ok: false });
    await run("secret", async () => {
      await command("playit.secret", { secret: value });
      setSecret("");
      setClaim(null);
      setFlash({ msg: "Secret saved on this machine", ok: true });
    });
  }

  async function saveAdvanced(values: SettingValues) {
    try {
      await command("network.use", { target_provider: "playit", ...values });
      await refresh();
      setFlash({ msg: "playit settings saved. Restart playit to use them.", ok: true });
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    }
  }

  const advancedValues = useMemo<SettingValues>(
    () => ({ target_host: d.target_host ?? "127.0.0.1", target_port: d.target_port ?? 25565, auto_start: Boolean(d.auto_start), binary_path: d.binary_override ?? "" }),
    [d.target_host, d.target_port, d.auto_start, d.binary_override],
  );

  if (error && !network) {
    return (
      <>
        <PageHeader title="Network" />
        <ErrorState what="network status" error={error} onRetry={refresh} />
      </>
    );
  }
  if (!network) {
    return (
      <>
        <PageHeader title="Network" subtitle="Play from anywhere with playit.gg, or keep the server on your LAN." />
        <div className="space-y-3">
          <SkeletonBar width="50%" />
          <SkeletonBar width="80%" />
        </div>
      </>
    );
  }

  const provider = network.active || network.provider || "direct";
  const hasSecret = Boolean(d.has_secret);
  const hasBinary = Boolean(d.binary);
  const running = Boolean(d.running);
  const publicJoin = network.public_join || playit?.public_join || null;
  const tunnelReady = Boolean(publicJoin || d.tunnel_count);
  const plat = d.platform || {};
  const claimShown = liveClaim && liveClaim.state !== "idle" && !(liveClaim.state === "claimed" && hasSecret);
  const claimEnded = liveClaim && !liveClaim.active && liveClaim.state !== "idle" && liveClaim.state !== "claimed";

  return (
    <>
      <PageHeader
        title="Network"
        subtitle="Play from anywhere with playit.gg, or keep the server on your LAN. The playit secret never leaves this computer."
        meta={<StatusPill tone={provider === "playit" ? (running ? "ok" : "warn") : "neutral"}>{provider === "playit" ? "playit" : "Direct / LAN"}</StatusPill>}
        actions={
          <>
            <Button size="sm" variant="ghost" href={d.agents_url || "https://playit.gg/account/agents"}>
              playit agents
            </Button>
            <Button size="sm" variant="ghost" href={d.support_url || "https://playit.gg/support/"}>
              Support
            </Button>
          </>
        }
      />
      <div className="space-y-5">
        <StatStrip
          items={[
            { label: "Mode", value: provider === "playit" ? "playit" : "Direct", sub: provider === "playit" ? "public tunnel" : "LAN and port forward" },
            { label: "playit agent", value: running ? "Running" : "Stopped", tone: running ? "ok" : "neutral", sub: d.pid ? `pid ${d.pid}` : hasBinary ? "installed" : "not downloaded" },
            { label: "Claim", value: hasSecret ? "Claimed" : "Not claimed", tone: hasSecret ? "ok" : "warn", sub: hasSecret ? "secret in playit.toml" : "step 2 below" },
            { label: "Public address", value: publicJoin ? <span className="font-mono text-[15px]">{publicJoin}</span> : "—", sub: d.tunnel_count != null ? `${d.tunnel_count} tunnel${d.tunnel_count === 1 ? "" : "s"}` : "after the tunnel step" },
          ]}
        />
        {d.last_error && <Callout tone="bad" title="playit reported an error">{String(d.last_error)}</Callout>}

        <div className="grid gap-5 min-[1200px]:grid-cols-[minmax(0,1fr)_360px]">
          <Panel title="Set up playit" meta={`${[hasBinary, hasSecret, tunnelReady, running && provider === "playit"].filter(Boolean).length} of 4 done`}>
            <ol className="m-0 list-none p-0">
              <Step n={1} done={hasBinary} active={!hasBinary} title="Download the playit agent">
                <p className="m-0">
                  {plat.platform === "macos"
                    ? "playit has no macOS release binary yet. Build it from source and set a custom binary under Advanced below."
                    : "Downloads the official playit v0.17.1 release from GitHub into the agent's data folder."}
                </p>
                <Button gate="playit.setup" size="sm" icon={<Download />} loading={busy === "install"} disabled={!!busy} onClick={() => run("install", async () => {
                  await command("playit.setup", { claim: false, open_browser: false, wait_exchange: false });
                  setFlash({ msg: "playit agent downloaded", ok: true });
                })}>
                  {hasBinary ? "Re-check download" : "Download playit"}
                </Button>
                {d.binary && <Mono className="block truncate">{String(d.binary)}</Mono>}
              </Step>

              <Step n={2} done={hasSecret} active={!hasSecret} title="Claim this agent on playit.gg">
                {hasSecret && !claimShown ? (
                  <div className="flex flex-wrap items-center gap-3">
                    <span className="text-fg-2">Claimed. The secret is stored in playit.toml on this computer.</span>
                    <Button gate="playit.claim.start" size="sm" variant="ghost" disabled={!!busy} onClick={() => {
                      if (confirm("Claim again and replace the stored secret? The old playit agent stops working here.")) void startClaim(true);
                    }}>
                      Claim again
                    </Button>
                  </div>
                ) : liveClaim?.active ? (
                  <ClaimCard claim={liveClaim} busy={busy === "cancel"} onCancel={() => run("cancel", async () => setClaim((await command("playit.claim.cancel")) as ClaimStatus))} />
                ) : (
                  <>
                    <p className="m-0">Shows a code and a link. Open the link, sign in to playit.gg and approve; the agent picks up the secret by itself.</p>
                    {claimEnded && (
                      <Callout tone={CLAIM_TONE[liveClaim!.state] ?? "warn"} title={liveClaim!.state === "cancelled" ? "Claim cancelled" : "Claim not finished"}>
                        {liveClaim!.message}
                      </Callout>
                    )}
                    <Button gate="playit.claim.start" size="sm" variant="primary" icon={<Plug />} loading={busy === "claim"} disabled={!!busy} onClick={() => startClaim(hasSecret)}>
                      {claimEnded ? "Start a new claim" : "Start claim"}
                    </Button>
                  </>
                )}
                {secretBlocked ? (
                  <p className="m-0 text-[11.5px] text-fg-3">Pasting a secret key: {secretBlocked}</p>
                ) : (
                <details className="group rounded-md border border-line">
                  <summary className="cursor-pointer list-none px-3 py-2 text-[12px] text-fg-2 hover:text-fg">Paste a secret key instead</summary>
                  <form className="flex flex-wrap gap-2 border-t border-line p-3" onSubmit={saveSecret}>
                    <TextInput
                      type="password"
                      aria-label="playit secret key"
                      value={secret}
                      onChange={(e) => setSecret(e.target.value)}
                      placeholder={hasSecret ? "Replaces the stored secret" : "64-character hex key"}
                      className="min-w-[16rem] flex-1 font-mono text-[12px]"
                    />
                    <Button size="sm" type="submit" loading={busy === "secret"} disabled={!!busy}>
                      Save secret
                    </Button>
                    <p className="m-0 w-full text-[11.5px] text-fg-3">
                      For a key from{" "}
                      <a href={d.setup_secret_url || "https://playit.gg/account/agents"} target="_blank" rel="noopener noreferrer">
                        playit.gg
                      </a>
                      . Not the claim link or the 10-character code.
                    </p>
                  </form>
                </details>
                )}
              </Step>

              <Step n={3} done={tunnelReady} active={hasSecret && !tunnelReady} title="Minecraft Java tunnel">
                <p className="m-0">
                  Creates or fixes a Minecraft Java tunnel to <Mono>{playit?.target || "127.0.0.1:25565"}</Mono> through the playit API, and starts the agent.
                </p>
                <Button gate="playit.tunnel.ensure" size="sm" disabled={!hasSecret || !!busy} loading={busy === "tunnel"} onClick={() => run("tunnel", async () => {
                  const data = await command("playit.tunnel.ensure");
                  const pub = (data.public_endpoint as string) || ((data.tunnel as { public_endpoint?: string } | undefined)?.public_endpoint);
                  if (data.tunnel_error) setFlash({ msg: String(data.tunnel_error), ok: false });
                  else setFlash({ msg: pub ? `Tunnel ready: ${pub}` : "Tunnel set up; the public address follows shortly", ok: true });
                })}>
                  Ensure tunnel
                </Button>
              </Step>

              <Step n={4} done={running && provider === "playit"} active={hasSecret && !running} title="Run playit">
                <div className="flex flex-wrap gap-2">
                  <Button gate="playit.start" size="sm" variant="primary" icon={<Play />} disabled={!hasSecret || !!busy} loading={busy === "start"} onClick={() => run("start", async () => {
                    await command("network.use", { provider: "playit" });
                    const data = await command("playit.start");
                    const pub = (data.public_endpoint as string) || ((data.tunnel as { public_endpoint?: string } | undefined)?.public_endpoint);
                    if (data.tunnel_error) setFlash({ msg: String(data.tunnel_error), ok: false });
                    else setFlash({ msg: pub ? `playit is up. Join at ${pub}` : "playit starting", ok: true });
                  })}>
                    Use playit and start
                  </Button>
                  <Button gate="playit.stop" size="sm" icon={<Square />} disabled={!running || !!busy} loading={busy === "stop"} onClick={() => run("stop", async () => {
                    await command("playit.stop");
                    setFlash({ msg: "playit stopped", ok: true });
                  })}>
                    Stop
                  </Button>
                  <Button gate="network.use" size="sm" variant="ghost" icon={<Unplug />} disabled={provider === "direct" || !!busy} loading={busy === "direct"} onClick={() => run("direct", async () => {
                    await command("network.use", { provider: "direct" });
                    setFlash({ msg: "Using direct / LAN", ok: true });
                  })}>
                    Direct / LAN only
                  </Button>
                </div>
              </Step>
            </ol>
          </Panel>

          <div className="space-y-5">
            <Panel title="Status">
              <KeyValues
                rows={[
                  ["Public address", publicJoin ? <CopyText key="p" value={publicJoin} /> : <span key="p" className="text-fg-3">none yet</span>],
                  ["Forwards to", <Mono key="t">{playit?.target || "—"}</Mono>],
                  ["Tunnel state", playit?.status || "—"],
                  ["Secret", hasSecret ? "stored (playit.toml)" : "missing"],
                  ["Release", <Mono key="r">{String(d.release_pin || "—")}</Mono>],
                  ["Platform", plat.platform || "—"],
                ]}
              />
            </Panel>
            {(plat.install_methods?.length || plat.notes?.length || plat.apt_snippet) && (
              <Panel title="Platform notes" meta={plat.platform}>
                <ul className="m-0 list-disc space-y-1 pl-4 text-[12px] leading-relaxed text-fg-3">
                  {[...(plat.install_methods ?? []), ...(plat.notes ?? [])].map((m) => (
                    <li key={m}>{m}</li>
                  ))}
                </ul>
                {plat.apt_snippet && <pre className="m-0 mt-3 overflow-auto rounded-md border border-line bg-ink-2 p-3 font-mono text-[11.5px] text-fg-2">{plat.apt_snippet}</pre>}
              </Panel>
            )}
          </div>
        </div>

        <div className="max-w-[980px]">
          <h2 className="m-0 mt-2 text-[15px] font-semibold text-fg">Advanced</h2>
          <SettingsForm gate="network.use" specs={PLAYIT_SPECS} values={advancedValues} onSave={saveAdvanced} intro={{ "playit tunnel": "Saved on this computer. Region and tunnel type are fixed (global, Minecraft Java)." }} />
          <DangerZone className="mt-4">
            <DangerRow
              title="Reset playit"
              desc="Stops playit, deletes the stored secret and switches back to direct / LAN. You need to claim again afterwards."
              action={
                <Button gate="playit.reset" size="sm" variant="danger" disabled={!!busy} loading={busy === "reset"} onClick={() => {
                  if (!confirm("Stop playit and delete the stored secret on this computer?")) return;
                  void run("reset", async () => {
                    await command("playit.reset");
                    setClaim(null);
                    setFlash({ msg: "playit reset. Secret deleted.", ok: true });
                  });
                }}>
                  Reset playit
                </Button>
              }
            />
          </DangerZone>
        </div>
      </div>
    </>
  );
}
