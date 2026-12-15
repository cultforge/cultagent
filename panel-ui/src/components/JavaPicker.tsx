/**
 * Java choice for the agent default or one server: automatic, an installed runtime the
 * agent found, or a custom path. "" means automatic. The backend checks the choice on save.
 */
import { useEffect, useState } from "react";
import { javaApi, type JavaInfo, type JavaRuntime } from "../lib/api";
import { Mono, Select, TextInput } from "./kit";

const CUSTOM = "\u0000custom";

const name = (r: JavaRuntime) => `Java ${r.major ?? "?"}${r.vendor ? ` · ${r.vendor}` : ""}`;

export function JavaPicker({ value, saved, onChange, serverId, label, invalid }: { value: string; saved: unknown; onChange: (v: string) => void; serverId?: string; label: string; invalid?: boolean }) {
  const [info, setInfo] = useState<JavaInfo | null>(null);
  const [custom, setCustom] = useState(false);
  useEffect(() => {
    javaApi.list(serverId).then(setInfo, () => setInfo(null));
  }, [serverId, saved]);

  const runtimes = info?.runtimes ?? [];
  const server = info?.server;
  const need = server?.required_major ?? 0;
  const selected = custom || (value !== "" && !runtimes.some((r) => r.path === value)) ? CUSTOM : value;
  const auto = server?.auto;
  const autoLabel = !server
    ? "Automatic (newest Java that fits each server)"
    : auto?.java
      ? auto.source === "default"
        ? `Agent default (Java ${auto.java.major})`
        : `Automatic (Java ${auto.java.major}, recommended)`
      : `Automatic (no Java ${need}+ found)`;

  return (
    <div className="space-y-2">
      <Select
        aria-label={label}
        value={selected}
        onChange={(e) => {
          setCustom(e.target.value === CUSTOM);
          if (e.target.value !== CUSTOM) onChange(e.target.value);
        }}
      >
        <option value="">{autoLabel}</option>
        {runtimes.map((r) => {
          const old = (r.major ?? 0) < need;
          return (
            <option key={r.path} value={r.path} disabled={old}>
              {`${name(r)} · ${r.path}${old ? ` (too old: needs Java ${need}+)` : ""}`}
            </option>
          );
        })}
        <option value={CUSTOM}>Custom path…</option>
      </Select>
      {selected === CUSTOM && (
        <TextInput aria-label={`${label}: path to java`} value={value} placeholder="path to java.exe" invalid={invalid} className="font-mono text-[12px]" onChange={(e) => onChange(e.target.value)} />
      )}
      {server && (
        <div className="space-y-0.5 text-[11.5px] text-fg-3">
          {server.running && (
            <div>
              Running on {name(server.running)} · <Mono>{server.running.path}</Mono>
            </div>
          )}
          {server.next_start.java ? (
            <div>
              {server.running ? "Next start uses" : "Starts with"} {name(server.next_start.java)} · <Mono>{server.next_start.java.path}</Mono>
            </div>
          ) : (
            server.next_start.error && <div className="text-bad">{server.next_start.error}</div>
          )}
        </div>
      )}
    </div>
  );
}
