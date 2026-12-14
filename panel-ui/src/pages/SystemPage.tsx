import { useEffect, useState } from "react";
import { Stethoscope } from "lucide-react";
import { Button } from "../components/Button";
import { DataTable } from "../components/DataTable";
import { ErrorState, KeyValues, Panel, SkeletonBar, StatStrip, StatusPill, type KitTone } from "../components/kit";
import { PageHeader } from "../components/PageHeader";
import { cultApi, flatMetrics, humanizeError, type FlatMetrics } from "../lib/api";
import { fmtSize } from "./BackupsPage";

type Check = { name: string; ok: boolean; detail?: string; required?: boolean };
type Doctor = { ok?: boolean; checks?: Check[]; version?: string; product?: string };
type Sys = { os?: string; release?: string; architecture?: string; cpu_count?: number; ram?: { total?: number; available?: number }; disk?: { total?: number; free?: number } };

const tone = (v: number | null | undefined): KitTone => (v == null ? "neutral" : v >= 90 ? "bad" : v >= 75 ? "warn" : "neutral");
const pct = (v: number | null | undefined) => (v != null ? `${Math.round(v)}%` : "—");

export function SystemPage() {
  const [metrics, setMetrics] = useState<FlatMetrics>({});
  const [sys, setSys] = useState<Sys | null>(null);
  const [raw, setRaw] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [doctor, setDoctor] = useState<Doctor | null>(null);
  const [doctorError, setDoctorError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let alive = true;
    const load = () =>
      cultApi
        .metrics()
        .then((res) => {
          if (!alive) return;
          setRaw(res);
          setSys((res.system as Sys) || {});
          setMetrics(flatMetrics(res));
          setError(null);
        })
        .catch((e) => alive && setError(humanizeError(e)));
    load();
    const t = setInterval(load, 8000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  async function runDoctor() {
    setBusy(true);
    try {
      const res = await cultApi.command("node.doctor");
      setDoctor((res.data as Doctor) || {});
      setDoctorError(null);
    } catch (e) {
      setDoctorError(humanizeError(e));
    } finally {
      setBusy(false);
    }
  }

  const failedRequired = doctor?.checks?.filter((c) => c.required && !c.ok).length ?? 0;

  return (
    <>
      <PageHeader title="System" subtitle="The machine this agent runs on, and the agent's own health checks." />
      <div className="space-y-5">
        <StatStrip
          items={[
            { label: "CPU", value: pct(metrics.cpu_percent), tone: tone(metrics.cpu_percent), sub: sys?.cpu_count ? `${sys.cpu_count} threads` : undefined },
            { label: "Memory", value: pct(metrics.memory_percent), tone: tone(metrics.memory_percent), sub: metrics.memory_used_gb != null ? `${metrics.memory_used_gb} of ${metrics.memory_total_gb} GB` : undefined },
            { label: "Disk", value: pct(metrics.disk_percent), tone: tone(metrics.disk_percent), sub: sys?.disk?.free != null ? `${fmtSize(sys.disk.free)} free` : undefined },
          ]}
        />
        <div className="grid gap-5 min-[1200px]:grid-cols-[minmax(0,1fr)_380px]">
          <Panel
            title="Doctor"
            meta={doctor ? (failedRequired ? `${failedRequired} required check${failedRequired === 1 ? "" : "s"} failing` : "required checks pass") : "loopback bind, Java, identity, data folders, playit"}
            flush
            actions={
              <Button gate="node.doctor" size="sm" icon={<Stethoscope />} loading={busy} onClick={runDoctor}>
                {doctor ? "Run again" : "Run checks"}
              </Button>
            }
          >
            {doctorError ? (
              <ErrorState what="doctor results" error={doctorError} onRetry={runDoctor} />
            ) : (
              <DataTable<Check>
                bare
                label="Checks"
                rows={doctor?.checks ?? []}
                loading={busy && !doctor}
                rowKey={(c) => c.name}
                rowTone={(c) => (!c.ok && c.required ? "bad" : undefined)}
                empty={{ title: "Not run yet", body: "Run the checks to see whether this host is set up correctly." }}
                columns={[
                  { id: "name", header: "Check", width: 170, cell: (c) => <span className="font-mono text-[11.5px] text-fg">{c.name}</span> },
                  { id: "state", header: "Result", width: 110, cell: (c) => (c.ok ? <StatusPill tone="ok">Pass</StatusPill> : <StatusPill tone={c.required ? "bad" : "warn"}>{c.required ? "Fail" : "Optional"}</StatusPill>) },
                  { id: "detail", header: "Detail", cell: (c) => <span className="block truncate select-text" title={c.detail}>{c.detail}</span> },
                ]}
              />
            )}
          </Panel>
          <div className="space-y-5">
            <Panel title="Host">
              {error && !sys ? (
                <div className="text-[12.5px] text-bad">{error}</div>
              ) : !sys ? (
                <SkeletonBar />
              ) : (
                <KeyValues
                  rows={[
                    ["OS", `${sys.os ?? "—"} ${sys.release ?? ""}`],
                    ["Architecture", sys.architecture ?? "—"],
                    ["CPU threads", sys.cpu_count ?? "—"],
                    ["Memory", fmtSize(sys.ram?.total)],
                    ["Disk", sys.disk?.total != null ? `${fmtSize(sys.disk.free)} free of ${fmtSize(sys.disk.total)}` : "—"],
                    ["Agent", doctor?.version ? `${doctor.product ?? "CultForge Agent"} ${doctor.version}` : <span className="text-fg-3">Run checks to read</span>],
                  ]}
                />
              )}
            </Panel>
            <details className="group rounded-lg border border-line bg-ink-1">
              <summary className="flex h-10 cursor-pointer list-none items-center px-4 text-[13px] font-semibold text-fg">Raw metrics</summary>
              <pre className="m-0 max-h-[360px] overflow-auto border-t border-line p-4 font-mono text-[11.5px] text-fg-2">{raw ? JSON.stringify(raw, null, 2) : "Loading…"}</pre>
            </details>
          </div>
        </div>
      </div>
    </>
  );
}
