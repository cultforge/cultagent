import { useCallback, useEffect, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { RotateCw } from "lucide-react";
import { Button } from "../components/Button";
import { Callout, ErrorState, Mono, SkeletonBar } from "../components/kit";
import { PageHeader } from "../components/PageHeader";
import { SettingsForm } from "../components/SettingsForm";
import type { ShellOutlet } from "../components/Shell";
import { humanizeError, settingsApi, type SettingsPayload, type SettingValues } from "../lib/api";

/** Agent-wide settings stored in config.yaml (port, logging, cloud sync, automation defaults). */
export function AdvancedPage() {
  const { setFlash } = useOutletContext<ShellOutlet>();
  const [data, setData] = useState<SettingsPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [restart, setRestart] = useState<string[]>([]);

  const load = useCallback(() => {
    setError(null);
    settingsApi
      .agent()
      .then(setData)
      .catch((e) => setError(humanizeError(e)));
  }, []);
  useEffect(load, [load]);

  async function save(values: SettingValues) {
    try {
      const res = await settingsApi.saveAgent(values);
      setData(res);
      const pending = res.restart_required ?? [];
      setRestart((r) => [...new Set([...r, ...pending])]);
      setFlash({ msg: pending.length ? "Saved to config.yaml. Restart the agent to apply." : "Saved and applied", ok: true });
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    }
  }

  const label = (key: string) => data?.specs.find((s) => s.key === key)?.label ?? key;

  return (
    <>
      <PageHeader
        title="Advanced"
        subtitle="Agent-wide settings from config.yaml. Server settings live on each server's Advanced tab; playit options are on Network."
        actions={
          <Button size="sm" icon={<RotateCw />} onClick={load}>
            Reload
          </Button>
        }
      />
      <div className="max-w-[980px] space-y-4">
        {restart.length > 0 && (
          <Callout tone="warn" title="Restart the agent to apply">
            Saved, waiting for a restart: {restart.map(label).join(", ")}.
          </Callout>
        )}
        {data?.config_path && (
          <Callout tone="neutral" title="Stored in">
            <Mono>{data.config_path}</Mono>
            {data.config_exists ? " · a .bak copy is written before each save, and comments in the file are not kept." : " · the file is created on first save."}
          </Callout>
        )}
        {error ? (
          <ErrorState what="agent settings" error={error} onRetry={load} />
        ) : !data ? (
          <div className="space-y-3 py-6">
            <SkeletonBar width="40%" />
            <SkeletonBar width="70%" />
            <SkeletonBar width="55%" />
          </div>
        ) : (
          <SettingsForm
            gate="PUT /v1/agent/settings"
            specs={data.specs}
            values={data.values}
            onSave={save}
            intro={{
              Panel: "This panel and the local API. They only ever listen on this computer.",
              Servers: "Defaults for every server on this agent.",
              "Cloud sync": "How often this agent talks to CultForge.",
              Automation: "Defaults for player automation and guild missions. Each server still opts in on its Automation tab.",
            }}
          />
        )}
      </div>
    </>
  );
}
