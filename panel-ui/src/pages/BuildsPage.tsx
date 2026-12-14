import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useOutletContext } from "react-router-dom";
import { AlertTriangle, Copy, Download, RefreshCw } from "lucide-react";
import { Button } from "../components/Button";
import { DataTable } from "../components/DataTable";
import { Callout, KeyValues, Mono, Panel, SearchField, StatusPill, Toolbar } from "../components/kit";
import { PageHeader } from "../components/PageHeader";
import type { ShellOutlet } from "../components/Shell";
import { cultApi, humanizeError, type GuildBuild } from "../lib/api";

function buildId(b: GuildBuild): string {
  return String(b.id || b.build_id || "");
}

function buildName(b: GuildBuild): string {
  return String(b.name || b.display_name || "Untitled build");
}

export function BuildsPage() {
  const { setFlash } = useOutletContext<ShellOutlet>();
  const [builds, setBuilds] = useState<GuildBuild[]>([]);
  const [loading, setLoading] = useState(true);
  const [warning, setWarning] = useState<string | null>(null);
  const [needsLogin, setNeedsLogin] = useState(false);
  const [query, setQuery] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [selected, setSelected] = useState<GuildBuild | null>(null);

  async function load() {
    setLoading(true);
    try {
      const res = await cultApi.builds();
      setBuilds(res.builds || []);
      setWarning(res.warning || null);
      setNeedsLogin(Boolean(res.needs_login));
    } catch (e) {
      setWarning(humanizeError(e));
      setBuilds([]);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, []);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return builds;
    return builds.filter((b) => {
      const hay = [buildName(b), buildId(b), b.loader, b.minecraft_version, b.tagline, b.version]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [builds, query]);

  async function copyId(id: string) {
    try {
      await navigator.clipboard.writeText(id);
      setFlash({ msg: "Build ID copied", ok: true });
    } catch {
      setFlash({ msg: "Copy failed", ok: false });
    }
  }

  async function install(b: GuildBuild) {
    const id = buildId(b);
    if (!id) return;
    setBusyId(id);
    try {
      await cultApi.command("builds.install", {
        build_id: id,
        include_optional: false,
      });
      setFlash({ msg: `Install started for ${buildName(b)}`, ok: true });
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setBusyId(null);
    }
  }

  const selId = selected ? buildId(selected) : "";

  return (
    <>
      <PageHeader
        title="Guild builds"
        subtitle="Published packs from your CultForge guild. Install one onto a server on this agent."
        actions={
          <Button icon={<RefreshCw />} loading={loading && builds.length > 0} onClick={() => load()}>
            Refresh
          </Button>
        }
      />
      <div className="space-y-5">
        {warning && (
          <Callout tone="warn" icon={<AlertTriangle />} title="Couldn't load some builds.">
            {warning}
            {needsLogin && (
              <>
                {" "}Run <Mono>cf-agent login</Mono>, then refresh.
              </>
            )}
          </Callout>
        )}

        <div className="grid gap-5 min-[1200px]:grid-cols-[minmax(0,1fr)_360px]">
          <div className="min-w-0 space-y-3">
            <Toolbar>
              <SearchField value={query} onChange={setQuery} placeholder="Search builds" />
              <div className="flex-1" />
              {builds.length > 0 && (
                <span className="text-[12px] text-fg-3 tabular">
                  {filtered.length} of {builds.length}
                </span>
              )}
            </Toolbar>
            <DataTable<GuildBuild>
              label="Builds"
              rows={filtered}
              loading={loading}
              rowKey={(b) => buildId(b) || buildName(b)}
              onRowClick={setSelected}
              rowTone={(b) => (selId && buildId(b) === selId ? "accent" : undefined)}
              empty={
                builds.length
                  ? { title: `No builds match "${query}"` }
                  : {
                      title: "No guild builds yet",
                      body: "Log in with a guild that publishes builds, or clone a server from the CLI.",
                      action: (
                        <div className="flex flex-wrap justify-center gap-2">
                          <Button size="sm" variant="primary" onClick={() => load()}>
                            Try again
                          </Button>
                          <Button size="sm" href="/panel/servers/new">
                            Create local server
                          </Button>
                        </div>
                      ),
                    }
              }
              columns={[
                {
                  id: "name",
                  header: "Build",
                  sort: (b) => buildName(b),
                  cell: (b) => (
                    <div className="min-w-0 leading-tight">
                      <div className="truncate text-[12.5px] font-medium text-fg">{buildName(b)}</div>
                      {b.tagline && <div className="truncate text-[11px] text-fg-3">{String(b.tagline)}</div>}
                    </div>
                  ),
                },
                { id: "loader", header: "Loader", width: 110, sort: (b) => b.loader, cell: (b) => <StatusPill dot={false}>{b.loader || "pack"}</StatusPill> },
                { id: "mc", header: "Minecraft", width: 100, sort: (b) => b.minecraft_version || b.version, cell: (b) => <span className="tabular">{b.minecraft_version || b.version || "—"}</span> },
                { id: "id", header: "ID", width: 130, cell: (b) => <Mono className="block truncate text-fg-3">{buildId(b) || "—"}</Mono> },
              ]}
            />
          </div>

          <Panel title={selected ? buildName(selected) : "Details"} meta={selected ? `${selected.loader || "—"} · MC ${selected.minecraft_version || selected.version || "—"}` : undefined} className="h-fit min-[1200px]:sticky min-[1200px]:top-0">
            {selected ? (
              <div className="space-y-4">
                {selected.tagline && <p className="m-0 text-[12.5px] leading-relaxed text-fg-2">{String(selected.tagline)}</p>}
                <KeyValues
                  rows={[
                    ["Build ID", <Mono key="id">{selId || "—"}</Mono>],
                    ...(selected.guild_id ? [["Guild", <Mono key="g">{String(selected.guild_id)}</Mono>] as [string, ReactNode]] : []),
                  ]}
                />
                <div className="flex flex-wrap gap-2">
                  <Button gate="builds.install" variant="primary" icon={<Download />} disabled={!selId || busyId === selId} loading={busyId === selId} onClick={() => install(selected)}>
                    Install content
                  </Button>
                  <Button icon={<Copy />} disabled={!selId} onClick={() => copyId(selId)}>
                    Copy ID
                  </Button>
                </div>
                <p className="m-0 text-[11.5px] leading-relaxed text-fg-3">
                  Install pulls mods and content into a local server. For a full clone use <Mono>cf-agent server-clone</Mono>.
                </p>
              </div>
            ) : (
              <p className="m-0 text-[12.5px] text-fg-3">Select a build to see details and actions.</p>
            )}
          </Panel>
        </div>
      </div>
    </>
  );
}
