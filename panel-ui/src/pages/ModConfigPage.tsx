import { useCallback, useEffect, useMemo, useState } from "react";
import { useOutletContext, useParams } from "react-router-dom";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { Button } from "../components/Button";
import { DataTable } from "../components/DataTable";
import { Callout, EmptyState, Field, Mono, Panel, SaveBar, Switch, Tabs, TextArea, TextInput } from "../components/kit";
import type { ServerOutlet } from "../layouts/ServerLayout";
import { cultApi, humanizeError } from "../lib/api";
import { fmtSize } from "./BackupsPage";

type ModField = {
  key: string;
  type: string;
  value: unknown;
  label: string;
};

type ConfigFile = { path: string; name: string; suffix: string; size: number };

export function ModConfigPage() {
  const { serverId = "" } = useParams();
  const { setFlash } = useOutletContext<ServerOutlet>();
  const [files, setFiles] = useState<ConfigFile[]>([]);
  const [listLoading, setListLoading] = useState(true);
  const [selected, setSelected] = useState("");
  const [fields, setFields] = useState<ModField[]>([]);
  const [raw, setRaw] = useState("");
  const [saved, setSaved] = useState<{ raw: string; fields: ModField[] }>({ raw: "", fields: [] });
  const [mode, setMode] = useState<"form" | "raw">("form");
  const [busy, setBusy] = useState(false);
  const [parseError, setParseError] = useState<string | null>(null);

  const loadList = useCallback(async () => {
    setListLoading(true);
    try {
      const res = await cultApi.modConfigs(serverId);
      setFiles(res.files || []);
    } finally {
      setListLoading(false);
    }
  }, [serverId]);

  const loadOne = useCallback(
    async (path: string) => {
      const res = await cultApi.modConfigGet(serverId, path);
      const nextFields = (res.fields as ModField[]) || [];
      setRaw(res.raw || "");
      setFields(nextFields);
      setSaved({ raw: res.raw || "", fields: nextFields });
      setParseError(res.parse_error || null);
      setMode(res.fields?.length ? "form" : "raw");
    },
    [serverId],
  );

  useEffect(() => {
    loadList().catch((e) => setFlash({ msg: humanizeError(e), ok: false }));
  }, [loadList, setFlash]);

  useEffect(() => {
    if (!selected) return;
    loadOne(selected).catch((e) => setFlash({ msg: humanizeError(e), ok: false }));
  }, [loadOne, selected, setFlash]);

  const values = useMemo(() => {
    const out: Record<string, unknown> = {};
    for (const f of fields) out[f.key] = f.value;
    return out;
  }, [fields]);

  // Only the active mode is saved, so only its edits count as unsaved.
  const dirty = !!selected && (mode === "raw" ? raw !== saved.raw : fields !== saved.fields);

  function setValue(key: string, value: unknown) {
    setFields((prev) => prev.map((x) => (x.key === key ? { ...x, value } : x)));
  }

  async function save() {
    if (!selected) return;
    setBusy(true);
    try {
      if (mode === "raw") {
        await cultApi.modConfigPut(serverId, selected, { raw });
      } else {
        await cultApi.modConfigPut(serverId, selected, { values });
      }
      setFlash({ msg: "Config saved", ok: true });
      await loadOne(selected);
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="grid gap-5 min-[1100px]:grid-cols-[280px_minmax(0,1fr)]">
        <Panel
          title="Mod configs"
          meta="files under config/"
          flush
          className="h-fit"
          actions={
            <Button size="sm" variant="ghost" icon={<RefreshCw />} onClick={() => loadList().catch(() => undefined)}>
              Reload
            </Button>
          }
        >
          <div className="max-h-[70vh] overflow-y-auto">
            <DataTable<ConfigFile>
              bare
              label="Config files"
              rows={files}
              loading={listLoading}
              pageSize={0}
              rowKey={(f) => f.path}
              onRowClick={(f) => setSelected(f.path)}
              rowTone={(f) => (f.path === selected ? "accent" : undefined)}
              empty={{ title: "No configs yet", body: "No .toml or .json files under config/." }}
              columns={[
                { id: "name", header: "File", cell: (f) => <span className={f.path === selected ? "font-mono text-[11.5px] text-fg" : "font-mono text-[11.5px]"} title={f.path}>{f.name}</span> },
                { id: "size", header: "Size", width: 76, align: "right", cell: (f) => <span className="font-mono text-[11px] text-fg-3 tabular">{fmtSize(f.size)}</span> },
              ]}
            />
          </div>
        </Panel>

        <Panel
          title={selected ? <Mono className="text-fg">{selected}</Mono> : "Options"}
          meta={selected && fields.length ? `${fields.length} options` : undefined}
          bodyClassName="flex min-h-[420px] flex-col gap-4"
        >
          {!selected ? (
            <EmptyState className="flex-1 justify-center" title="No file selected" body="Select a config file on the left to tune its options." />
          ) : (
            <>
              {parseError && (
                <Callout tone="bad" icon={<AlertTriangle />} title="Could not parse this file, so it opens as raw text.">
                  {parseError}
                </Callout>
              )}
              <Tabs<"form" | "raw">
                value={mode}
                onChange={(m) => (m === "raw" || fields.length ? setMode(m) : undefined)}
                tabs={[
                  { id: "form", label: "Form", count: fields.length || null },
                  { id: "raw", label: "Raw" },
                ]}
              />
              {mode === "raw" ? (
                <TextArea aria-label={`Raw contents of ${selected}`} className="min-h-[380px] flex-1 font-mono text-[12px]" value={raw} onChange={(e) => setRaw(e.target.value)} />
              ) : (
                <div className="grid max-h-[60vh] gap-4 overflow-auto pr-1 min-[1400px]:grid-cols-2">
                  {fields.map((f) =>
                    f.type === "bool" ? (
                      <div key={f.key} className="flex items-center justify-between gap-4 rounded-md border border-line bg-ink-1 px-3 py-2">
                        <Mono className="truncate">{f.key}</Mono>
                        <Switch gate="PUT /v1/servers/{id}/mod-configs" label={f.key} checked={Boolean(f.value)} onChange={(v) => setValue(f.key, v)} />
                      </div>
                    ) : (
                      <Field key={f.key} label={<Mono>{f.key}</Mono>}>
                        {f.type === "number" ? (
                          <TextInput
                            type="number"
                            aria-label={f.key}
                            className="font-mono"
                            value={Number(f.value)}
                            onChange={(e) => setValue(f.key, e.target.value === "" ? 0 : Number(e.target.value))}
                          />
                        ) : (
                          <TextInput type="text" aria-label={f.key} className="font-mono" value={String(f.value ?? "")} onChange={(e) => setValue(f.key, e.target.value)} />
                        )}
                      </Field>
                    ),
                  )}
                </div>
              )}
            </>
          )}
        </Panel>
      </div>
      <SaveBar
        gate="PUT /v1/servers/{id}/mod-configs"
        dirty={dirty}
        saving={busy}
        label={`Unsaved ${mode === "raw" ? "raw" : "form"} changes in ${selected}`}
        onDiscard={() => {
          setRaw(saved.raw);
          setFields(saved.fields);
        }}
        onSave={save}
      />
    </>
  );
}
