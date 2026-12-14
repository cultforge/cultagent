/**
 * Remote mode (?remote=1): the launcher relays this panel through api.cultforge.com.
 * The agent says what the remote actor may do (GET /v1/remote/policy); controls the actor
 * may not use are disabled with the agent's reason. Locally everything stays allowed.
 */
import { useEffect, useState } from "react";
import { REMOTE } from "./embed";

type Row = { method: string; path: string; level: string; allowed: boolean; reason: string | null };
/** `allowAll`: an older agent without /v1/remote/policy (404); the agent itself still enforces. */
export type RemotePolicy = { level: string; enabled?: boolean; allowAll?: boolean; routes: Array<Row & { re?: RegExp }>; commands: Row[] };

// Panel-used aliases the agent normalizes (cloud/registration.py ACTION_ALIASES).
const ALIASES: Record<string, string> = {
  "guild.servers.list": "agent.servers.list",
  "builds.install": "builds.provision",
  "playit.tunnel.ensure": "playit.start",
  "config.profile.diff": "config.profile.apply",
};
const LOCAL_ONLY = "Only available on the agent's own PC.";

let cached: Promise<RemotePolicy> | null = null;
export function loadPolicy(): Promise<RemotePolicy> {
  cached ??= fetch("/v1/remote/policy").then(async (r) => {
    if (r.status === 404) return { level: "", allowAll: true, routes: [], commands: [] };
    if (!r.ok) throw new Error(`policy ${r.status}`);
    const p = (await r.json()) as RemotePolicy;
    return { ...p, routes: p.routes.map((row) => ({ ...row, re: pattern(row.path) })) };
  });
  return cached;
}

function pattern(path: string): RegExp {
  const src = path
    .split(/(\{[^}]+\})/)
    .map((part) => (part.startsWith("{") ? "[^/]+" : part.replace(/[.*+?^$()|[\]\\]/g, "\\$&")))
    .join("");
  return new RegExp(`^${src}$`);
}

/**
 * Why a control is blocked, or null. `gate` is "METHOD /v1/path" for a route (path params may
 * stay as `{id}`) or a command name for POST /v1/command.
 */
export function blockReason(policy: RemotePolicy | null, gate: string | undefined): string | null {
  if (!REMOTE || !gate) return null;
  if (!policy) return "Checking remote access…";
  if (policy.allowAll) return null;
  const space = gate.indexOf(" ");
  if (space < 0) {
    const name = ALIASES[gate] ?? gate;
    const row = policy.commands.find((c) => c.path === name);
    return row ? (row.allowed ? null : row.reason || LOCAL_ONLY) : LOCAL_ONLY;
  }
  const method = gate.slice(0, space);
  const path = gate.slice(space + 1).split("?")[0];
  // First match wins, in the agent's route order (the start/stop catch-all is last).
  const row = policy.routes.find((r) => r.method === method && r.re?.test(path));
  return row ? (row.allowed ? null : row.reason || LOCAL_ONLY) : LOCAL_ONLY;
}

export function useRemotePolicy(): RemotePolicy | null {
  const [policy, setPolicy] = useState<RemotePolicy | null>(null);
  useEffect(() => {
    if (!REMOTE) return;
    let alive = true;
    loadPolicy().then(
      (p) => alive && setPolicy(p),
      () => alive && setPolicy({ level: "unknown", routes: [], commands: [] }),
    );
    return () => {
      alive = false;
    };
  }, []);
  return policy;
}

/** Reason the gated control is blocked for the remote actor, or null (always null locally). */
export function useBlock(gate: string | undefined): string | null {
  return blockReason(useRemotePolicy(), gate);
}
