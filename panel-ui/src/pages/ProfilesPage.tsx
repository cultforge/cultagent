import { useCallback, useEffect, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { Button } from "../components/Button";
import { DataTable } from "../components/DataTable";
import { Field, Panel, Select, TextInput } from "../components/kit";
import { PageHeader } from "../components/PageHeader";
import type { ShellOutlet } from "../components/Shell";
import { cultApi, humanizeError, type ServerRecord } from "../lib/api";

type Profile = {
  name: string;
  description?: string;
  keys?: number;
  values?: Record<string, unknown>;
};


export function ProfilesPage() {
  const { setFlash } = useOutletContext<ShellOutlet>();
  const [servers, setServers] = useState<ServerRecord[]>([]);
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [captureName, setCaptureName] = useState("");
  const [captureServer, setCaptureServer] = useState("");
  const [applyProfile, setApplyProfile] = useState("");
  const [applyServer, setApplyServer] = useState("");
  const [mode, setMode] = useState("merge");
  const [diffOut, setDiffOut] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const [srv, listed] = await Promise.all([
      cultApi.servers(),
      cultApi.command("config.profile.list"),
    ]);
    const rows = (srv.servers || []).map((r) => r.server);
    setServers(rows);
    setCaptureServer((prev) => prev || rows[0]?.server_id || "");
    setApplyServer((prev) => prev || rows[0]?.server_id || "");

    const raw = listed.data?.profiles;
    const list: Profile[] = Array.isArray(raw)
      ? raw.map((p) => {
          const row = p as Profile;
          const keys =
            typeof row.keys === "number"
              ? row.keys
              : row.values
                ? Object.keys(row.values).length
                : 0;
          return { ...row, keys };
        })
      : [];
    setProfiles(list);
    setError(null);
    setApplyProfile((prev) => prev || list[0]?.name || "");
  }, []);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        await refresh();
      } catch (e) {
        if (alive) setError(humanizeError(e));
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- initial load only
  }, []);

  async function capture(e: React.FormEvent) {
    e.preventDefault();
    if (!captureName.trim() || !captureServer) return;
    setBusy(true);
    try {
      await cultApi.command("config.profile.capture", {
        name: captureName.trim(),
        server_id: captureServer,
      }, captureServer);
      setFlash({ msg: "Profile captured", ok: true });
      setCaptureName("");
      await refresh();
    } catch (err) {
      setFlash({ msg: humanizeError(err), ok: false });
    } finally {
      setBusy(false);
    }
  }

  async function previewDiff() {
    if (!applyProfile || !applyServer) return null;
    const res = await cultApi.command(
      "config.profile.apply",
      {
        name: applyProfile,
        server_id: applyServer,
        mode,
        dry_run: true,
      },
      applyServer,
    );
    const data = res.data || {};
    setDiffOut(JSON.stringify(data.changes || {}, null, 2));
    return data;
  }

  async function apply(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      const preview = await previewDiff();
      const changes = (preview?.changes as Record<string, unknown>) || {};
      const count = Object.keys(changes).length;
      if (!count) {
        setFlash({ msg: "No changes to apply", ok: true });
        return;
      }
      if (!window.confirm(`Apply ${count} change(s)?`)) return;
      await cultApi.command(
        "config.profile.apply",
        {
          name: applyProfile,
          server_id: applyServer,
          mode,
          confirm: true,
        },
        applyServer,
      );
      setFlash({ msg: "Profile applied", ok: true });
    } catch (err) {
      setFlash({ msg: humanizeError(err), ok: false });
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader title="Config profiles" subtitle="Reusable server.properties snapshots. Capture one from a server, then preview the diff before applying it to another." />
      <div className="space-y-5">
        <DataTable<Profile>
          label="Profiles"
          rows={profiles}
          loading={loading}
          error={error}
          onRetry={() => refresh().catch((e) => setError(humanizeError(e)))}
          rowKey={(p) => p.name}
          empty={{ title: "No profiles yet", body: "Capture one from a server below." }}
          columns={[
            { id: "name", header: "Profile", sort: (p) => p.name, cell: (p) => <span className="font-medium text-fg">{p.name}</span> },
            { id: "keys", header: "Keys", width: 90, align: "right", sort: (p) => p.keys ?? 0, cell: (p) => <span className="tabular">{p.keys ?? 0}</span> },
            { id: "desc", header: "Description", cell: (p) => <span className="truncate text-fg-3">{p.description || ""}</span> },
          ]}
        />
        <div className="grid gap-5 min-[1200px]:grid-cols-2">
          <Panel title="Capture">
            <form className="space-y-4" onSubmit={capture}>
              <Field label="Profile name">
                <TextInput required placeholder="production" value={captureName} onChange={(e) => setCaptureName(e.target.value)} />
              </Field>
              <Field label="From server">
                <Select required value={captureServer} onChange={(e) => setCaptureServer(e.target.value)}>
                  {servers.length === 0 && <option value="">No servers</option>}
                  {servers.map((s) => (
                    <option key={s.server_id} value={s.server_id}>
                      {s.name} ({s.server_id})
                    </option>
                  ))}
                </Select>
              </Field>
              <Button gate="config.profile.capture" variant="primary" type="submit" disabled={busy || !servers.length || !captureName.trim()}>
                Capture properties
              </Button>
            </form>
          </Panel>
          <Panel title="Apply">
            <form className="space-y-4" onSubmit={apply}>
              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Profile">
                  <Select required value={applyProfile} onChange={(e) => setApplyProfile(e.target.value)} disabled={!profiles.length}>
                    {profiles.length === 0 && <option value="">No profiles yet</option>}
                    {profiles.map((p) => (
                      <option key={p.name} value={p.name}>
                        {p.name} ({p.keys ?? 0} keys)
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="Target server">
                  <Select required value={applyServer} onChange={(e) => setApplyServer(e.target.value)}>
                    {servers.map((s) => (
                      <option key={s.server_id} value={s.server_id}>
                        {s.name}
                      </option>
                    ))}
                  </Select>
                </Field>
              </div>
              <Field label="Mode" hint="Merge changes only the keys in the profile; replace makes the file match it.">
                <Select value={mode} onChange={(e) => setMode(e.target.value)}>
                  <option value="merge">Merge</option>
                  <option value="replace">Replace</option>
                </Select>
              </Field>
              <div className="flex flex-wrap gap-2">
                <Button
                  gate="config.profile.apply"
                  type="button"
                  disabled={busy || !profiles.length}
                  onClick={async () => {
                    try {
                      await previewDiff();
                    } catch (err) {
                      setFlash({ msg: humanizeError(err), ok: false });
                    }
                  }}
                >
                  Preview diff
                </Button>
                <Button gate="config.profile.apply" variant="primary" type="submit" disabled={busy || !profiles.length}>
                  Apply
                </Button>
              </div>
              {diffOut && <pre className="m-0 max-h-[240px] overflow-auto whitespace-pre-wrap rounded-md border border-line bg-void p-3 font-mono text-[11.5px] text-fg-2">{diffOut}</pre>}
            </form>
          </Panel>
        </div>
      </div>
    </>
  );
}
