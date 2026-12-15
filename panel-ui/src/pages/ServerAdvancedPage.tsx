import { useCallback, useEffect, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { Callout, ErrorState, SkeletonBar } from "../components/kit";
import { SettingsForm } from "../components/SettingsForm";
import type { ServerOutlet } from "../layouts/ServerLayout";
import { humanizeError, settingsApi, type SettingsPayload, type SettingValues } from "../lib/api";
import { isRunning } from "../lib/servers";

/** Per-server lifecycle, crash handling and Java (ServerRecord fields without other UI). */
export function ServerAdvancedPage() {
  const { detail, setFlash, refresh } = useOutletContext<ServerOutlet>();
  const serverId = detail?.server.server_id ?? "";
  const [data, setData] = useState<SettingsPayload | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    if (!serverId) return;
    setError(null);
    settingsApi
      .server(serverId)
      .then(setData)
      .catch((e) => setError(humanizeError(e)));
  }, [serverId]);
  useEffect(load, [load]);

  async function save(values: SettingValues) {
    try {
      setData(await settingsApi.saveServer(serverId, values));
      setFlash({ msg: "Server settings saved", ok: true });
      await refresh().catch(() => undefined);
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    }
  }

  const running = isRunning(detail?.status.state);
  return (
    <div className="max-w-[980px] space-y-4">
      {running && (
        <Callout tone="info" title="Server is running">
          Crash handling applies right away. Stop command, stop timeout and Java apply from the next start.
        </Callout>
      )}
      {error ? (
        <ErrorState what="server settings" error={error} onRetry={load} />
      ) : !data ? (
        <div className="space-y-3 py-6">
          <SkeletonBar width="40%" />
          <SkeletonBar width="70%" />
        </div>
      ) : (
        <SettingsForm
          gate="PUT /v1/servers/{id}/settings"
          serverId={serverId}
          specs={data.specs}
          values={data.values}
          onSave={save}
          intro={{
            Lifecycle: "Starting, stopping and what happens after a crash. Memory and JVM flags are on the JVM tab; server.properties on Config.",
            Java: "Which Java runs this server.",
          }}
        />
      )}
    </div>
  );
}
