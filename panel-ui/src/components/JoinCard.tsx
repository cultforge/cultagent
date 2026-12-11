import { Link } from "react-router-dom";
import { Copy } from "lucide-react";
import type { JoinInfo } from "../lib/api";
import { Button } from "./Button";
import { KeyValues, Panel } from "./kit";

type Props = {
  join?: JoinInfo | null;
  port: number;
  title?: string;
  onCopied?: (ok: boolean) => void;
};

export function JoinCard({ join, port, title = "Join address", onCopied }: Props) {
  const primary = join?.primary || `localhost:${port}`;
  const localhost = join?.localhost || `localhost:${port}`;

  async function copy() {
    try {
      await navigator.clipboard.writeText(primary);
      onCopied?.(true);
    } catch {
      onCopied?.(false);
    }
  }

  return (
    <Panel
      title={title}
      actions={
        <Button size="sm" variant="ghost" icon={<Copy />} onClick={copy}>
          Copy
        </Button>
      }
    >
      <p className="m-0 select-text break-all font-mono text-[14px] font-medium text-fg">{primary}</p>
      <KeyValues
        className="mt-3 border-t border-line pt-3"
        rows={[
          ["This PC", <span className="font-mono text-[11.5px] text-fg-2">{localhost}</span>],
          ...(join?.lan ? ([["LAN", <span className="font-mono text-[11.5px] text-fg-2">{join.lan}</span>]] as Array<[string, React.ReactNode]>) : []),
          [
            "Public",
            join?.public ? (
              <span className="font-mono text-[11.5px] text-fg-2">{join.public}</span>
            ) : (
              <Link to="/network" className="text-[12px]">
                Set up a playit tunnel
              </Link>
            ),
          ],
        ]}
      />
    </Panel>
  );
}
