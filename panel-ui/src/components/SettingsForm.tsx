/**
 * Settings rendered from backend specs (label, help, bounds, default, danger):
 * grouped sections, per-field validation and "reset to default", a warning on
 * risky fields, and the sticky SaveBar. The backend validates again on save.
 */
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { AlertTriangle, RotateCcw } from "lucide-react";
import type { SettingSpec, SettingValues } from "../lib/api";
import { cn } from "../lib/cn";
import { useBlock } from "../lib/remote";
import { JavaPicker } from "./JavaPicker";
import { Callout, SaveBar, Select, SettingsSection, Switch, TextInput } from "./kit";

type Draft = Record<string, unknown>;

const isNum = (s: SettingSpec) => s.type === "int" || s.type === "float";

function show(v: unknown): string {
  if (typeof v === "boolean") return v ? "on" : "off";
  if (v === "" || v == null) return "empty";
  return String(v);
}

/** Draft value (inputs keep numbers as text) -> typed value, or an error. */
function parseSetting(spec: SettingSpec, raw: unknown): { value?: unknown; error?: string } {
  if (spec.type === "bool") return { value: Boolean(raw) };
  const text = String(raw ?? "").trim();
  if (isNum(spec)) {
    if (text === "") return { error: "Required" };
    const n = Number(text);
    if (!Number.isFinite(n)) return { error: "Enter a number" };
    if (spec.type === "int" && !Number.isInteger(n)) return { error: "Enter a whole number" };
    if ((spec.min != null && n < spec.min) || (spec.max != null && n > spec.max)) return { error: `Between ${spec.min} and ${spec.max}` };
    return { value: n };
  }
  if (/[\r\n]/.test(text)) return { error: "One line only" };
  if (spec.type === "choice" && !spec.choices?.includes(text)) return { error: `One of ${spec.choices?.join(", ")}` };
  if (spec.maxlength && text.length > spec.maxlength) return { error: `At most ${spec.maxlength} characters` };
  if (spec.key === "stop_command" && !text.replace(/^\/+/, "")) return { error: "Required" };
  return { value: text };
}

function SettingRow({ spec, children, error, canReset, onReset, changed }: { spec: SettingSpec; children: ReactNode; error?: string; canReset: boolean; onReset: () => void; changed: boolean }) {
  const id = `setting-${spec.key}`;
  return (
    <div role="group" aria-labelledby={id} className="min-w-0">
      <div className="mb-1.5 flex items-baseline justify-between gap-3">
        <span id={id} className="text-[12.5px] font-medium text-fg-2">
          {spec.label}
          {changed && <span className="ml-2 text-[11px] font-normal text-warn">edited</span>}
        </span>
        {canReset && (
          <button type="button" onClick={onReset} className="inline-flex items-center gap-1 text-[11px] text-fg-3 hover:text-fg" title={`Default: ${show(spec.default)}`}>
            <RotateCcw className="size-3" />
            Reset to default
          </button>
        )}
      </div>
      {children}
      {error ? (
        <div className="mt-1 text-[11.5px] text-bad">{error}</div>
      ) : (
        <div className="mt-1 text-[11.5px] leading-relaxed text-fg-3">
          {spec.help} <span className="text-fg-4">Default: {show(spec.default)}.{spec.restart ? " Applies after the agent restarts." : ""}</span>
        </div>
      )}
      {spec.danger && (
        <div className={cn("mt-1.5 flex items-start gap-1.5 text-[11.5px] leading-relaxed", changed ? "text-warn" : "text-fg-3")}>
          <AlertTriangle className="mt-0.5 size-3 shrink-0 text-warn" />
          <span>{spec.danger}</span>
        </div>
      )}
    </div>
  );
}

export function SettingsForm({ specs, values, onSave, intro, gate, serverId }: { specs: SettingSpec[]; values: SettingValues; onSave: (changes: SettingValues) => Promise<void>; intro?: Record<string, ReactNode>; gate?: string; serverId?: string }) {
  const readOnly = useBlock(gate);
  const [draft, setDraft] = useState<Draft>(values);
  const [saving, setSaving] = useState(false);
  useEffect(() => setDraft(values), [values]);

  const parsed = useMemo(() => Object.fromEntries(specs.map((s) => [s.key, parseSetting(s, draft[s.key])])), [specs, draft]);
  const changedKeys = specs.filter((s) => {
    const p = parsed[s.key];
    return p.error != null || p.value !== values[s.key];
  });
  const errors = changedKeys.filter((s) => parsed[s.key].error);
  const groups = useMemo(() => [...new Set(specs.map((s) => s.group))], [specs]);
  const set = (key: string, v: unknown) => setDraft((d) => ({ ...d, [key]: v }));

  async function save() {
    const risky = changedKeys.filter((s) => s.danger);
    if (risky.length && !window.confirm(`Change ${risky.map((s) => s.label).join(", ")}?\n\n${risky.map((s) => s.danger).join("\n\n")}`)) return;
    setSaving(true);
    try {
      await onSave(Object.fromEntries(changedKeys.map((s) => [s.key, parsed[s.key].value])));
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      {readOnly && <Callout tone="info" title="Read-only here" className="mb-4">{readOnly}</Callout>}
      {groups.map((g) => (
        <SettingsSection key={g} title={g} desc={intro?.[g]}>
          {specs
            .filter((s) => s.group === g)
            .map((s) => {
              const v = draft[s.key];
              const p = parsed[s.key];
              const changed = p.error != null || p.value !== values[s.key];
              const atDefault = !p.error && p.value === s.default;
              const label = s.label;
              let input: ReactNode;
              if (s.type === "bool") {
                input = (
                  <div className="flex items-center justify-between gap-6 rounded-md border border-line bg-ink-1 px-3.5 py-2.5">
                    <span className="text-[12.5px] text-fg-2">{v ? "On" : "Off"}</span>
                    <Switch checked={Boolean(v)} onChange={(on) => set(s.key, on)} label={label} />
                  </div>
                );
              } else if (s.type === "choice") {
                input = (
                  <Select aria-label={label} value={String(v ?? "")} onChange={(e) => set(s.key, e.target.value)}>
                    {s.choices?.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </Select>
                );
              } else if (s.type === "java") {
                input = <JavaPicker label={label} value={String(v ?? "")} saved={values[s.key]} serverId={serverId} invalid={Boolean(p.error)} onChange={(val) => set(s.key, val)} />;
              } else {
                input = (
                  <TextInput
                    aria-label={label}
                    type={isNum(s) ? "number" : "text"}
                    inputMode={isNum(s) ? (s.type === "int" ? "numeric" : "decimal") : undefined}
                    min={s.min}
                    max={s.max}
                    step={s.type === "float" ? "any" : undefined}
                    value={String(v ?? "")}
                    placeholder={s.placeholder}
                    invalid={Boolean(p.error)}
                    className={cn(s.type === "path" || s.key.endsWith("command") ? "font-mono text-[12px]" : "", isNum(s) && "max-w-[200px]")}
                    onChange={(e) => set(s.key, e.target.value)}
                  />
                );
              }
              return (
                <SettingRow key={s.key} spec={s} error={p.error} changed={changed} canReset={!atDefault} onReset={() => set(s.key, s.default)}>
                  {input}
                </SettingRow>
              );
            })}
        </SettingsSection>
      ))}
      <SaveBar
        dirty={changedKeys.length > 0}
        saving={saving}
        onDiscard={() => setDraft(values)}
        onSave={save}
        gate={gate}
        blocked={errors.length ? `Fix ${errors.length} field${errors.length === 1 ? "" : "s"} first` : null}
        label={`${changedKeys.length} unsaved change${changedKeys.length === 1 ? "" : "s"}`}
      />
    </>
  );
}
