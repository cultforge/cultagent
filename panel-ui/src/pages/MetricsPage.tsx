import { useEffect, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { Panel, StatStrip, type KitTone } from "../components/kit";
import type { ServerOutlet } from "../layouts/ServerLayout";
import { cultApi, flatMetrics, humanizeError, type FlatMetrics } from "../lib/api";
import { formatUptime, isRunning } from "../lib/servers";

type Sample = { t: number; cpu: number | null; mem: number | null; players: number };
const KEEP = 120; // 10 minutes at 5 s

const tone = (v: number | null | undefined): KitTone => (v == null ? "neutral" : v >= 90 ? "bad" : v >= 75 ? "warn" : "neutral");
const pct = (v: number | null | undefined) => (v != null ? `${Math.round(v)}%` : "—");

/** A 0–max line over the samples collected while this page is open. */
function Spark({ values, max = 100, label }: { values: Array<number | null>; max?: number; label: string }) {
  const W = 600;
  const H = 120;
  const pts = values.map((v, i) => (v == null ? null : [values.length < 2 ? W : (i / (KEEP - 1)) * W, H - (Math.min(v, max) / max) * (H - 4) - 2] as const));
  const d = pts.reduce((acc, p, i) => (p ? `${acc}${acc && pts[i - 1] ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}` : acc), "");
  return (
    <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="h-[120px] w-full" role="img" aria-label={label}>
      {[0.25, 0.5, 0.75].map((f) => (
        <line key={f} x1="0" x2={W} y1={H * f} y2={H * f} stroke="rgb(255 255 255 / 0.05)" strokeWidth="1" vectorEffect="non-scaling-stroke" />
      ))}
      {d && <path d={d} fill="none" stroke="var(--a)" strokeWidth="1.5" vectorEffect="non-scaling-stroke" strokeLinejoin="round" />}
    </svg>
  );
}

export function MetricsPage() {
  const { detail } = useOutletContext<ServerOutlet>();
  const [metrics, setMetrics] = useState<FlatMetrics>({});
  const [samples, setSamples] = useState<Sample[]>([]);
  const [error, setError] = useState<string | null>(null);
  const players = Number(detail?.status.players ?? 0);

  useEffect(() => {
    let alive = true;
    async function tick() {
      try {
        const m = flatMetrics(await cultApi.metrics());
        if (!alive) return;
        setMetrics(m);
        setError(null);
        setSamples((s) => [...s.slice(-(KEEP - 1)), { t: Date.now(), cpu: m.cpu_percent ?? null, mem: m.memory_percent ?? null, players }]);
      } catch (e) {
        if (alive) setError(humanizeError(e));
      }
    }
    tick();
    const t = setInterval(tick, 5000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [players]);

  const status = detail?.status;
  const running = isRunning(status?.state);
  const span = samples.length > 1 ? `last ${Math.max(1, Math.round((samples[samples.length - 1].t - samples[0].t) / 60000))} min` : "collecting";

  return (
    <div className="space-y-5">
      {error && <div className="text-[12.5px] text-bad">Couldn't read host metrics: {error}</div>}
      <StatStrip
        items={[
          { label: "Host CPU", value: pct(metrics.cpu_percent), tone: tone(metrics.cpu_percent), sub: "all cores" },
          { label: "Host memory", value: pct(metrics.memory_percent), tone: tone(metrics.memory_percent), sub: metrics.memory_used_gb != null ? `${metrics.memory_used_gb} of ${metrics.memory_total_gb} GB` : undefined },
          { label: "Disk", value: pct(metrics.disk_percent), tone: tone(metrics.disk_percent), sub: "agent volume" },
          { label: "Players", value: `${status?.players ?? 0}${status?.max_players != null ? ` / ${status.max_players}` : ""}`, sub: running ? `up ${formatUptime(status?.uptime_seconds)}` : "server stopped" },
        ]}
      />
      <div className="grid gap-5 min-[1200px]:grid-cols-2">
        <Panel title="CPU" meta={span}>
          <Spark label="Host CPU over time" values={samples.map((s) => s.cpu)} />
        </Panel>
        <Panel title="Memory" meta={span}>
          <Spark label="Host memory over time" values={samples.map((s) => s.mem)} />
        </Panel>
      </div>
      <p className="m-0 text-[11.5px] text-fg-3">The agent reports host totals; the charts cover the time this page has been open.</p>
    </div>
  );
}
