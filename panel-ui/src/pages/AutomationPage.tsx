/**
 * Player automation and missions for one server (docs/automation): bridge
 * state, rules, missions, executions, recent events and the mission planner.
 * Read-mostly; authoring rules and missions stays in the CLI / YAML for now.
 */
import { useCallback, useEffect, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { Info, RefreshCw } from "lucide-react";
import { Button } from "../components/Button";
import { CopyText } from "../components/CopyText";
import { DataTable } from "../components/DataTable";
import { Callout, ErrorState, KeyValues, Panel, RelTime, SaveBar, SettingsSection, SkeletonBar, StatStrip, StatusPill, Switch, Tabs, ToggleRow, type KitTone } from "../components/kit";
import type { ServerOutlet } from "../layouts/ServerLayout";
import {
  automationApi,
  humanizeError,
  type AutomationEvent,
  type AutomationExecution,
  type AutomationRule,
  type AutomationStatus,
  type Mission,
  type PlannerStatus,
} from "../lib/api";

type Tab = "rules" | "missions" | "executions" | "events" | "planner" | "settings";
type Prefs = { enabled: boolean; planner: boolean; guild_missions: boolean };

const STATE_TONE: Record<string, KitTone> = {
  running: "ok",
  connected: "ok",
  active: "ok",
  completed: "ok",
  done: "ok",
  waiting_for_bridge: "warn",
  degraded: "warn",
  pending: "warn",
  pending_approval: "warn",
  retrying: "warn",
  offered: "info",
  failed: "bad",
  error: "bad",
  dead: "bad",
  expired: "neutral",
  withdrawn: "neutral",
  cancelled: "neutral",
  disabled: "neutral",
};
const human = (s?: string | null) => (s ? s.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase()) : "—");
const pill = (s?: string | null) => <StatusPill tone={STATE_TONE[s ?? ""] ?? "neutral"}>{human(s)}</StatusPill>;

function useLoad<T>(fn: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const load = useCallback(async () => {
    setLoading(true);
    try {
      setData(await fn());
      setError(null);
    } catch (e) {
      setError(humanizeError(e));
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(() => {
    load();
  }, [load]);
  return { data, error, loading, load };
}

export function AutomationPage() {
  const { detail, setFlash } = useOutletContext<ServerOutlet>();
  const sid = detail?.server.server_id ?? "";
  const [tab, setTab] = useState<Tab>("rules");
  const status = useLoad<AutomationStatus>(() => automationApi.status(sid), [sid]);
  const s = status.data;
  const live = !!s?.eligible && !!s?.prefs?.enabled && !!s?.agent_enabled;

  useEffect(() => {
    if (!sid) return;
    const t = setInterval(() => status.load(), 10000);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sid]);

  if (status.loading && !s) {
    return (
      <div className="space-y-3" aria-busy>
        <SkeletonBar width="40%" />
        <SkeletonBar width="70%" />
      </div>
    );
  }
  if (!s) {
    return (
      <div className="rounded-lg border border-line">
        <ErrorState what="automation status" error={status.error ?? "No response"} onRetry={status.load} />
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {!s.agent_enabled && (
        <Callout tone="warn" icon={<Info />} title="Automation is off for this agent">
          Set <code className="text-fg-2">automation.enabled: true</code> in the agent config to use rules and missions.
        </Callout>
      )}
      {s.agent_enabled && !s.eligible && s.eligibility !== "disabled" && (
        <Callout tone="neutral" icon={<Info />} title="This server can't run automation">
          {human(s.eligibility)}. Automation needs a Forge 1.20.1 server with the CultBridge mod.
        </Callout>
      )}
      {s.agent_enabled && s.eligibility === "disabled" && (
        <Callout tone="info" icon={<Info />} title="Automation is off for this server" action={<Button size="sm" onClick={() => setTab("settings")}>Settings</Button>}>
          Turn it on to track player progress, run reward rules and offer missions. It applies on the next start.
        </Callout>
      )}

      <StatStrip
        items={[
          { label: "Bridge", value: human(s.bridge?.state ?? s.state), sub: s.bridge?.mod_version ? `mod ${s.bridge.mod_version}` : `jar ${s.bridge_jar?.version ?? "—"}`, tone: STATE_TONE[s.bridge?.state ?? s.state ?? ""] },
          { label: "Players", value: s.players?.online ?? 0, sub: `${s.players?.known ?? 0} known` },
          { label: "Events", value: s.counters?.events ?? 0, sub: s.counters?.gaps ? `${s.counters.gaps} gaps` : `${s.counters?.frames ?? 0} frames` },
          { label: "Active missions", value: s.missions?.active_missions ?? 0, sub: `${s.missions?.counters?.completed ?? 0} completed` },
          { label: "Guild missions", value: human(s.guild_missions?.capability), sub: s.guild_missions?.last_error ?? (s.prefs?.guild_missions ? "on" : "off"), tone: s.guild_missions?.last_error ? "warn" : undefined },
        ]}
      />

      <div className="flex items-center gap-3">
        <Tabs<Tab>
          className="flex-1"
          value={tab}
          onChange={setTab}
          tabs={[
            { id: "rules", label: "Rules" },
            { id: "missions", label: "Missions" },
            { id: "executions", label: "Executions" },
            { id: "events", label: "Events" },
            { id: "planner", label: "Planner" },
            { id: "settings", label: "Settings" },
          ]}
        />
      </div>

      {tab === "settings" ? (
        <AutomationSettings sid={sid} status={s} onSaved={status.load} setFlash={setFlash} />
      ) : !live ? (
        <div className="rounded-lg border border-line">
          <ErrorState what={tab} error={s.prefs?.enabled ? `Not available: ${human(s.eligibility)}.` : "Automation is off for this server. Turn it on under Settings."} />
        </div>
      ) : tab === "rules" ? (
        <RulesTab sid={sid} setFlash={setFlash} />
      ) : tab === "missions" ? (
        <MissionsTab sid={sid} setFlash={setFlash} />
      ) : tab === "executions" ? (
        <ExecutionsTab sid={sid} setFlash={setFlash} />
      ) : tab === "events" ? (
        <EventsTab sid={sid} />
      ) : (
        <PlannerTab sid={sid} />
      )}
    </div>
  );
}

type Flash = ServerOutlet["setFlash"];

function RulesTab({ sid, setFlash }: { sid: string; setFlash: Flash }) {
  const q = useLoad(() => automationApi.rules(sid), [sid]);
  const [busy, setBusy] = useState<string | null>(null);
  async function toggle(r: AutomationRule, on: boolean) {
    const commands = (r.actions ?? []).includes("run_command");
    if (commands && !window.confirm(`"${r.name || r.rule_id}" runs console commands. ${on ? "Enable" : "Disable"} it?`)) return;
    setBusy(r.rule_id);
    try {
      await automationApi.toggleRule(sid, r.rule_id, on, commands);
      await q.load();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setBusy(null);
    }
  }
  return (
    <DataTable<AutomationRule>
      label="Rules"
      rows={q.data?.rules ?? []}
      loading={q.loading}
      error={q.error}
      onRetry={q.load}
      rowKey={(r) => r.rule_id}
      empty={{ title: "No rules yet", body: <>Rules reward players for what they do in game. Add one with <code className="text-fg-2">cf-agent exec automation.rules.upsert</code>; see docs/automation/rules.md.</> }}
      columns={[
        { id: "name", header: "Rule", sort: (r) => r.name || r.rule_id, cell: (r) => <div className="min-w-0 leading-tight"><div className="truncate font-medium text-fg">{r.name || r.rule_id}</div><div className="truncate font-mono text-[11px] text-fg-3">{r.rule_id}</div></div> },
        { id: "trigger", header: "Trigger", width: 170, sort: (r) => r.trigger, cell: (r) => <span className="font-mono text-[11.5px]">{r.trigger ?? "—"}</span> },
        { id: "actions", header: "Actions", width: 200, cell: (r) => <span className="truncate">{(r.actions ?? []).join(", ") || "—"}</span> },
        { id: "repeat", header: "Repeat", width: 110, cell: (r) => human(r.repeat) },
        { id: "state", header: "State", width: 110, sort: (r) => r.state, cell: (r) => pill(r.state) },
        { id: "updated", header: "Updated", width: 100, align: "right", sort: (r) => r.updated_at, cell: (r) => <RelTime at={r.updated_at} /> },
        { id: "on", header: "On", width: 64, align: "right", cell: (r) => <Switch gate="POST /v1/servers/{id}/automation/rules/{rule}:toggle" label={`Enable ${r.name || r.rule_id}`} checked={!!r.enabled} disabled={busy === r.rule_id} onChange={(v) => toggle(r, v)} /> },
      ]}
    />
  );
}

function MissionsTab({ sid, setFlash }: { sid: string; setFlash: Flash }) {
  const q = useLoad(() => automationApi.missions(sid), [sid]);
  async function act(m: Mission, action: "withdraw" | "approve") {
    if (action === "withdraw" && !window.confirm(`Withdraw "${m.title || m.mission_id}" for every player?`)) return;
    try {
      await automationApi.missionAction(sid, m.mission_id, action);
      setFlash({ msg: action === "approve" ? "Mission approved" : "Mission withdrawn", ok: true });
      await q.load();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    }
  }
  return (
    <DataTable<Mission>
      label="Missions"
      rows={q.data?.missions ?? []}
      loading={q.loading}
      error={q.error}
      onRetry={q.load}
      rowKey={(m) => m.mission_id}
      empty={{ title: "No missions", body: "Missions arrive from your guild, from the planner, or are authored locally." }}
      columns={[
        { id: "title", header: "Mission", sort: (m) => m.title || m.mission_id, cell: (m) => <div className="min-w-0 leading-tight"><div className="truncate font-medium text-fg">{m.title || m.mission_id}</div><div className="truncate font-mono text-[11px] text-fg-3">{m.mission_id}</div></div> },
        { id: "source", header: "Source", width: 100, sort: (m) => m.source, cell: (m) => human(m.source) },
        { id: "state", header: "State", width: 150, sort: (m) => m.state, cell: (m) => pill(m.state) },
        { id: "open", header: "Open", width: 70, align: "right", sort: (m) => m.open_assignments ?? 0, cell: (m) => <span className="tabular">{m.open_assignments ?? 0}</span> },
        { id: "done", header: "Done", width: 70, align: "right", sort: (m) => m.completed ?? 0, cell: (m) => <span className="tabular">{m.completed ?? 0}</span> },
        { id: "ends", header: "Ends", width: 100, align: "right", sort: (m) => m.ends_at ?? 0, cell: (m) => <RelTime at={m.ends_at} /> },
        {
          id: "act",
          header: "",
          width: 110,
          align: "right",
          cell: (m) =>
            m.state === "pending_approval" ? (
              <Button gate="POST /v1/servers/{id}/missions/{m}:approve" size="sm" variant="ghost" onClick={() => act(m, "approve")}>Approve</Button>
            ) : m.state === "active" ? (
              <Button gate="POST /v1/servers/{id}/missions/{m}:withdraw" size="sm" variant="ghost" onClick={() => act(m, "withdraw")}>Withdraw</Button>
            ) : null,
        },
      ]}
    />
  );
}

function ExecutionsTab({ sid, setFlash }: { sid: string; setFlash: Flash }) {
  const q = useLoad(() => automationApi.executions(sid), [sid]);
  async function act(x: AutomationExecution, action: "retry" | "cancel") {
    try {
      await automationApi.executionAction(sid, x.exec_id, action);
      await q.load();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    }
  }
  return (
    <DataTable<AutomationExecution>
      label="Executions"
      rows={q.data?.executions ?? []}
      loading={q.loading}
      error={q.error}
      onRetry={q.load}
      rowKey={(x) => x.exec_id}
      rowTone={(x) => (x.state === "failed" || x.state === "dead" ? "bad" : undefined)}
      empty={{ title: "Nothing has run yet", body: "Each time a rule or mission pays out, its reward delivery shows here." }}
      columns={[
        { id: "rule", header: "Rule / mission", sort: (x) => x.rule_id, cell: (x) => <span className="font-mono text-[11.5px] text-fg">{x.rule_id}</span> },
        { id: "player", header: "Player", width: 230, cell: (x) => <CopyText value={x.player_uuid} /> },
        { id: "state", header: "State", width: 120, sort: (x) => x.state, cell: (x) => pill(x.state) },
        { id: "attempts", header: "Tries", width: 64, align: "right", sort: (x) => x.attempts, cell: (x) => <span className="tabular">{x.attempts}</span> },
        { id: "failure", header: "Failure", cell: (x) => <span className="truncate text-fg-3" title={x.failure_detail ?? undefined}>{x.failure_code ?? ""}</span> },
        { id: "at", header: "Created", width: 100, align: "right", sort: (x) => x.created_at ?? 0, cell: (x) => <RelTime at={x.created_at} /> },
        {
          id: "act",
          header: "",
          width: 90,
          align: "right",
          cell: (x) =>
            x.state === "failed" || x.state === "dead" ? (
              <Button gate="POST /v1/servers/{id}/automation/executions/{x}:retry" size="sm" variant="ghost" onClick={() => act(x, "retry")}>Retry</Button>
            ) : x.state === "pending" || x.state === "retrying" ? (
              <Button gate="POST /v1/servers/{id}/automation/executions/{x}:cancel" size="sm" variant="ghost" onClick={() => act(x, "cancel")}>Cancel</Button>
            ) : null,
        },
      ]}
    />
  );
}

function EventsTab({ sid }: { sid: string }) {
  const q = useLoad(() => automationApi.events(sid), [sid]);
  return (
    <DataTable<AutomationEvent>
      label="Events"
      rows={q.data?.events ?? []}
      loading={q.loading}
      error={q.error}
      onRetry={q.load}
      pageSize={50}
      rowKey={(e) => `${e.seq}-${e.type}-${e.ts}`}
      empty={{ title: "No events yet", body: "Joins, kills, crafts and other player events from the bridge mod land here." }}
      columns={[
        { id: "type", header: "Event", width: 200, sort: (e) => e.type, cell: (e) => <span className="font-mono text-[11.5px] text-fg">{e.type}</span> },
        { id: "player", header: "Player", cell: (e) => <span className="truncate">{String(e.name ?? e.player ?? e.player_uuid ?? "—")}</span> },
        { id: "seq", header: "Seq", width: 90, align: "right", sort: (e) => e.seq, cell: (e) => <span className="font-mono text-[11.5px] tabular">{e.seq ?? "—"}</span> },
        { id: "ts", header: "When", width: 110, align: "right", sort: (e) => e.ts, cell: (e) => <RelTime at={e.ts} /> },
      ]}
      defaultSort={{ id: "ts", dir: "desc" }}
      bare={false}
    />
  );
}

function PlannerTab({ sid }: { sid: string }) {
  const q = useLoad<PlannerStatus>(() => automationApi.planner(sid), [sid]);
  const p = q.data;
  if (q.error && !p) return <div className="rounded-lg border border-line"><ErrorState what="the planner" error={q.error} onRetry={q.load} /></div>;
  if (!p) return <SkeletonBar width="50%" />;
  return (
    <div className="grid gap-5 min-[1200px]:grid-cols-2">
      <Panel title="Planner" meta={p.enabled ? "on" : p.disabled_reason ?? "off"} actions={<Button size="sm" variant="ghost" icon={<RefreshCw />} onClick={q.load}>Refresh</Button>}>
        <KeyValues
          rows={[
            ["State", p.enabled ? <StatusPill tone="ok">On</StatusPill> : <StatusPill>{human(p.disabled_reason) || "Off"}</StatusPill>],
            ["Last round", <RelTime at={p.last_round_at} />],
            ["Decisions", p.decisions_total ?? 0],
            ["Completion rate", p.completion_rate != null ? `${Math.round(p.completion_rate * 100)}%` : "—"],
            ["Last error", p.last_error ? <span className="text-bad">{p.last_error}</span> : <span className="text-fg-3">None</span>],
          ]}
        />
      </Panel>
      <Panel title="Settings and counters">
        <KeyValues rows={[...Object.entries(p.settings ?? {}), ...Object.entries(p.counters ?? {})].map(([k, v]) => [human(k), <span className="font-mono text-[11.5px] tabular">{String(v)}</span>])} />
      </Panel>
    </div>
  );
}

function AutomationSettings({ sid, status, onSaved, setFlash }: { sid: string; status: AutomationStatus; onSaved: () => void; setFlash: Flash }) {
  const saved: Prefs = { enabled: !!status.prefs?.enabled, planner: !!status.prefs?.planner, guild_missions: !!status.prefs?.guild_missions };
  const [draft, setDraft] = useState<Prefs>(saved);
  const [saving, setSaving] = useState(false);
  const dirty = draft.enabled !== saved.enabled || draft.planner !== saved.planner || draft.guild_missions !== saved.guild_missions;
  const set = (k: keyof Prefs) => (v: boolean) => setDraft((d) => ({ ...d, [k]: v }));

  async function save() {
    setSaving(true);
    try {
      await automationApi.configure(sid, draft);
      setFlash({ msg: "Saved. Applies on the next server start.", ok: true });
      onSaved();
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setSaving(false);
    }
  }

  return (
    <div>
      <SettingsSection title="Automation" desc="Tracks player progress through the CultBridge mod and pays out rule and mission rewards. Changes apply on the next start.">
        <ToggleRow label="Automation for this server" hint={status.eligible ? "Forge 1.20.1 with the bridge mod." : human(status.eligibility)}>
          <Switch gate="POST /v1/servers/{id}/automation" label="Automation for this server" checked={draft.enabled} onChange={set("enabled")} />
        </ToggleRow>
      </SettingsSection>
      <SettingsSection title="Missions" desc="Where missions come from.">
        <ToggleRow label="Mission planner" hint="Generates missions from the item economy and how players play.">
          <Switch gate="POST /v1/servers/{id}/automation" label="Mission planner" checked={draft.planner} onChange={set("planner")} />
        </ToggleRow>
        <ToggleRow label="Guild missions" hint="Accept missions your guild publishes from CultForge.">
          <Switch gate="POST /v1/servers/{id}/automation" label="Guild missions" checked={draft.guild_missions} onChange={set("guild_missions")} />
        </ToggleRow>
      </SettingsSection>
      <SaveBar gate="POST /v1/servers/{id}/automation" dirty={dirty} saving={saving} onDiscard={() => setDraft(saved)} onSave={save} />
    </div>
  );
}
