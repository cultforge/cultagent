import { useState } from "react";
import { useOutletContext, useParams } from "react-router-dom";
import { RefreshCw } from "lucide-react";
import { Button } from "../components/Button";
import { ConsoleInput } from "../components/ConsoleInput";
import { ConsoleLog } from "../components/ConsoleLog";
import { StatusPill } from "../components/kit";
import { useConsoleWs } from "../hooks/useConsoleWs";
import type { ServerOutlet } from "../layouts/ServerLayout";
import { humanizeError } from "../lib/api";

export function TerminalPage() {
  const { serverId = "" } = useParams();
  const { setFlash } = useOutletContext<ServerOutlet>();
  const [cmd, setCmd] = useState("");
  const [sending, setSending] = useState(false);
  const { lines, base, transport, sendCommand, refresh } = useConsoleWs(serverId);

  async function send(command: string) {
    setSending(true);
    try {
      await sendCommand(command);
      setCmd("");
    } catch (err) {
      setFlash({ msg: humanizeError(err), ok: false });
    } finally {
      setSending(false);
    }
  }

  return (
    // Fills the viewport below the server header: 48px top bar + ~124px header + paddings.
    <div className="flex h-[calc(100vh-250px)] min-h-[420px] min-w-0 flex-col overflow-hidden rounded-lg border border-line bg-ink-1">
      <header className="flex h-10 shrink-0 items-center gap-3 border-b border-line px-4">
        <h2 className="m-0 text-[13px] font-semibold text-fg">Console</h2>
        <StatusPill tone={transport === "ws" ? "ok" : transport === "poll" ? "warn" : "neutral"}>{transport === "ws" ? "Live" : transport === "poll" ? "Polling" : "Connecting"}</StatusPill>
        <span className="text-[11.5px] text-fg-3 tabular">{base + lines.length > 0 ? `${lines.length.toLocaleString()} lines` : ""}</span>
        <div className="flex-1" />
        <span className="text-[11.5px] text-fg-4">Tab completes · ↑ history</span>
        <Button size="sm" variant="ghost" icon={<RefreshCw />} onClick={() => refresh().catch(() => undefined)}>
          Refresh
        </Button>
      </header>
      <div className="flex min-h-0 flex-1 flex-col p-3">
        <ConsoleLog lines={lines} base={base} empty="No output yet. Start the server to see its log." />
        <div className="mt-3">
          <ConsoleInput gate="POST /v1/servers/{id}/console" value={cmd} onChange={setCmd} onSubmit={send} disabled={sending} />
        </div>
      </div>
    </div>
  );
}
