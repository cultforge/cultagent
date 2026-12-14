import { useCallback, useEffect, useMemo, useState, type ComponentType } from "react";
import { useOutletContext, useParams } from "react-router-dom";
import { Archive, Boxes, File, FileText, Folder, FolderUp, Globe, Library, Package, Settings } from "lucide-react";
import { Button } from "../components/Button";
import { DataTable } from "../components/DataTable";
import { EmptyState, Mono, Panel, SaveBar, StatusPill } from "../components/kit";
import type { ServerOutlet } from "../layouts/ServerLayout";
import { cultApi, humanizeError, type FileItem } from "../lib/api";
import { cn } from "../lib/cn";
import { fmtSize } from "./BackupsPage";

const IMPORTANT_KIND_ORDER: Record<string, number> = {
  world: 0,
  mods: 1,
  config: 2,
  logs: 3,
  crash: 4,
  libraries: 5,
  packs: 6,
  backup: 7,
};

const NAME_KIND: Record<string, string> = {
  world: "world",
  mods: "mods",
  config: "config",
  configs: "config",
  defaultconfigs: "config",
  logs: "logs",
  "crash-reports": "crash",
  libraries: "libraries",
  resourcepacks: "packs",
  datapacks: "packs",
  shaderpacks: "packs",
  backups: "backup",
};

function resolveKind(item: FileItem): string | null {
  if (!item.is_dir) return null;
  if (item.folder_kind) return item.folder_kind;
  if (item.is_world) return "world";
  return NAME_KIND[item.name.toLowerCase()] || null;
}

function sortFiles(items: FileItem[]): FileItem[] {
  return [...items].sort((a, b) => {
    const aDir = a.is_dir ? 0 : 1;
    const bDir = b.is_dir ? 0 : 1;
    if (aDir !== bDir) return aDir - bDir;
    const aKind = resolveKind(a);
    const bKind = resolveKind(b);
    const aImp = aKind != null ? 0 : 1;
    const bImp = bKind != null ? 0 : 1;
    if (aImp !== bImp) return aImp - bImp;
    if (aKind && bKind) {
      const ao = IMPORTANT_KIND_ORDER[aKind] ?? 50;
      const bo = IMPORTANT_KIND_ORDER[bKind] ?? 50;
      if (ao !== bo) return ao - bo;
    }
    return a.name.localeCompare(b.name, undefined, { sensitivity: "base" });
  });
}

const KIND_ICON: Record<string, { Icon: ComponentType<{ className?: string }>; cls: string }> = {
  world: { Icon: Globe, cls: "text-accent" },
  mods: { Icon: Boxes, cls: "text-warn" },
  config: { Icon: Settings, cls: "text-fg-2" },
  logs: { Icon: FileText, cls: "text-fg-3" },
  crash: { Icon: FileText, cls: "text-bad" },
  libraries: { Icon: Library, cls: "text-fg-3" },
  packs: { Icon: Package, cls: "text-fg-2" },
  backup: { Icon: Archive, cls: "text-fg-2" },
};

function ItemIcon({ item, kind }: { item: FileItem; kind: string | null }) {
  const { Icon, cls } = item.is_dir ? KIND_ICON[kind ?? ""] ?? { Icon: Folder, cls: "text-fg-3" } : { Icon: File, cls: "text-fg-3" };
  return <Icon className={cn("size-4 shrink-0", cls)} />;
}

const BADGE_KINDS = new Set(["world", "mods", "config", "crash", "logs"]);

export function FilesPage() {
  const { serverId = "" } = useParams();
  const { setFlash } = useOutletContext<ServerOutlet>();
  const [path, setPath] = useState(".");
  const [items, setItems] = useState<FileItem[]>([]);
  const [preview, setPreview] = useState<{ path: string; content: string; saved: string } | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const load = useCallback(
    async (rel: string) => {
      setLoading(true);
      try {
        const res = await cultApi.files(serverId, rel);
        setItems(res.items || []);
        setPath(rel);
        setPreview(null);
      } catch (e) {
        setFlash({ msg: humanizeError(e), ok: false });
      } finally {
        setLoading(false);
      }
    },
    [serverId, setFlash],
  );

  useEffect(() => {
    load(".");
  }, [load]);

  const sorted = useMemo(() => sortFiles(items), [items]);

  async function openItem(item: FileItem) {
    if (item.is_dir) {
      await load(item.path);
      return;
    }
    try {
      const res = await cultApi.fileRead(serverId, item.path);
      const content = res.content || "";
      setPreview({ path: item.path, content, saved: content });
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    }
  }

  function parentPath(rel: string) {
    if (!rel || rel === ".") return ".";
    const parts = rel.replace(/\\/g, "/").split("/").filter(Boolean);
    parts.pop();
    return parts.length ? parts.join("/") : ".";
  }

  async function savePreview() {
    if (!preview) return;
    setSaving(true);
    try {
      await cultApi.fileWrite(serverId, preview.path, preview.content);
      setPreview({ ...preview, saved: preview.content });
      setFlash({ msg: "File saved", ok: true });
    } catch (e) {
      setFlash({ msg: humanizeError(e), ok: false });
    } finally {
      setSaving(false);
    }
  }

  const dirty = !!preview && preview.content !== preview.saved;

  return (
    <>
      <div className="grid gap-5 min-[1100px]:grid-cols-[minmax(280px,0.9fr)_minmax(0,1.3fr)]">
        <Panel
          title="Files"
          meta={<Mono className="text-fg-3">{path}</Mono>}
          flush
          actions={
            <Button size="sm" variant="ghost" icon={<FolderUp />} disabled={path === "."} onClick={() => load(parentPath(path))}>
              Up
            </Button>
          }
        >
          <div className="max-h-[560px] overflow-y-auto">
            <DataTable<FileItem>
              bare
              label="Files"
              rows={sorted}
              loading={loading}
              pageSize={0}
              rowKey={(i) => i.path}
              onRowClick={openItem}
              rowTone={(i) => (preview?.path === i.path ? "accent" : undefined)}
              empty={{ title: "Empty folder" }}
              columns={[
                {
                  id: "name",
                  header: "Name",
                  cell: (item) => {
                    const kind = resolveKind(item);
                    return (
                      <span className="flex min-w-0 items-center gap-2">
                        <ItemIcon item={item} kind={kind} />
                        <span className="truncate text-fg">{item.name}</span>
                        {kind && BADGE_KINDS.has(kind) && <StatusPill dot={false} tone={kind === "crash" ? "bad" : kind === "world" ? "accent" : "neutral"}>{kind}</StatusPill>}
                      </span>
                    );
                  },
                },
                { id: "size", header: "Size", width: 90, align: "right", cell: (item) => (item.is_dir ? null : <span className="font-mono text-[11px] text-fg-3 tabular">{fmtSize(item.size)}</span>) },
              ]}
            />
          </div>
        </Panel>

        <Panel title={preview ? <Mono className="text-fg">{preview.path}</Mono> : "Editor"} meta={dirty ? "edited" : undefined} bodyClassName="flex min-h-[460px] flex-col">
          {preview ? (
            <textarea
              aria-label={`Contents of ${preview.path}`}
              spellCheck={false}
              value={preview.content}
              onChange={(e) => setPreview({ ...preview, content: e.target.value })}
              className="min-h-[420px] flex-1 resize-none rounded-md border border-line bg-ink-2 p-3 font-mono text-[12px] leading-relaxed text-fg outline-none focus:border-accent/60"
            />
          ) : (
            <EmptyState className="flex-1 justify-center" title="No file open" body="Select a file on the left to preview and edit it." />
          )}
        </Panel>
      </div>
      <SaveBar gate="PUT /v1/servers/{id}/files/content" dirty={dirty} saving={saving} onDiscard={() => preview && setPreview({ ...preview, content: preview.saved })} onSave={savePreview} label={preview ? `Unsaved changes in ${preview.path}` : undefined} />
    </>
  );
}
