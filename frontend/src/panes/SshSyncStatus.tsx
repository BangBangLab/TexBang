import { useEffect, useRef, useState } from "react";
import api, { type SshConflict, type SshProjectSource, type SshSync } from "../api";
import { download } from "../chrome";
import { Button } from "../ui/Button";
import { Heading, Pressable } from "../ui/controls";
import { Sheet } from "../ui/Sheet";

function label(status: SshSync | null): string {
  if (!status) return "Checking sync…";
  const pending = status.pending ? `${status.pending} pending` : "";
  if (status.state === "offline") return pending ? `SSH offline · ${pending}` : "SSH offline";
  if (status.state === "conflict") {
    const count = status.conflicts.length;
    return count === 1 ? "1 sync conflict" : `${count} sync conflicts`;
  }
  if (pending) return pending;
  return status.state === "syncing" ? "Syncing…" : "Synced to remote";
}

function ConflictSide({ side, item, working, choose }: {
  side: "local" | "remote"; item: SshConflict; working: boolean; choose: () => void;
}) {
  const local = side === "local";
  const kind = local ? item.localKind : item.remoteKind;
  const url = local ? item.localUrl : item.remoteUrl;
  const name = local ? "Local" : "Remote";
  return (
    <div className="flex flex-wrap items-center gap-2 py-1">
      <span className="t-meta min-w-22 text-ink-2">{name} · {kind}</span>
      {url ? (
        <Button size="inline" variant="ghost" onClick={() => void download(
          url, `${side}-${item.path.split("/").pop()}`, `the ${side} conflict copy`,
        )}>Download {side} copy</Button>
      ) : null}
      <Button size="inline" variant="ghost" className="ml-auto" disabled={working}
        onClick={choose}>Use {side} {kind === "deleted" ? "deletion" : "version"}</Button>
    </div>
  );
}

export default function SshSyncStatus({ projectId, source }: { projectId: string; source: SshProjectSource }) {
  const [status, setStatus] = useState<SshSync | null>(null);
  const [open, setOpen] = useState(false);
  const [pollError, setPollError] = useState("");
  const [actionError, setActionError] = useState("");
  const [preserved, setPreserved] = useState("");
  const [working, setWorking] = useState(false);
  const [refreshAfterAction, setRefreshAfterAction] = useState(0);
  const version = useRef(0);
  const acting = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    const expected = version.current;
    let timer: number;
    let fetching = false;

    async function refresh() {
      window.clearTimeout(timer);
      if (document.hidden || fetching || acting.current || controller.signal.aborted) return;
      fetching = true;
      try {
        const answer = await api.sshSync(projectId, controller.signal);
        if (controller.signal.aborted || expected !== version.current) return;
        setStatus(answer);
        setPollError("");
      } catch (error) {
        if (!controller.signal.aborted && expected === version.current) {
          setPollError(error instanceof Error ? error.message : String(error));
        }
      } finally {
        fetching = false;
        if (!controller.signal.aborted && expected === version.current) timer = window.setTimeout(refresh, 3000);
      }
    }

    void refresh();
    document.addEventListener("visibilitychange", refresh);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [projectId, refreshAfterAction]);

  async function change(request: () => Promise<SshSync>) {
    if (acting.current) return;
    acting.current = true;
    version.current += 1;
    setWorking(true);
    setActionError("");
    try {
      const answer = await request();
      setStatus(answer);
      setPollError("");
      if (answer.preservedPath) setPreserved(answer.preservedPath);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : String(error));
    } finally {
      acting.current = false;
      setWorking(false);
      setRefreshAfterAction((count) => count + 1);
    }
  }

  const text = pollError ? "Sync status unavailable" : label(status);
  const path = `${source.alias}:${source.path}`;
  const needsAttention = Boolean(pollError || status?.state === "offline" || status?.conflicts.length);

  return (
    <>
      <Pressable className="nx-foot t-meta flex h-7 w-full shrink-0 items-center gap-2 px-3 text-ink-2 hover:text-ink"
        data-testid="ssh-sync-status" title={`SSH sync · ${path}`} aria-haspopup="dialog"
        aria-expanded={open} onClick={() => setOpen(true)}>
        <span className="shrink-0">SSH</span>
        <span className="min-w-0 flex-1 truncate text-left font-mono" dir="auto">{path}</span>
        <span aria-live="polite" className={needsAttention ? "shrink-0 text-warn" : "shrink-0"}>{text}</span>
      </Pressable>
      {open ? (
        <Sheet open onClose={() => setOpen(false)} label="SSH sync" testid="ssh-sync-sheet" width={560}>
          <Heading level={2} display>SSH sync</Heading>
          <p className="t-meta mt-2 break-all font-mono text-ink-2">{path}</p>
          <p role="status" className="t-ui mt-3 text-ink">{text}</p>
          {status?.state === "offline" ? (
            <p className="t-meta mt-1 text-ink-2">Edits saved to OmniTex can sync when this host reconnects.</p>
          ) : null}
          {status?.lastSyncedAt ? (
            <p className="t-meta mt-1 text-ink-3">Last synced {new Date(status.lastSyncedAt * 1000).toLocaleString()}</p>
          ) : null}
          {status?.message ? <p className="t-meta mt-2 whitespace-pre-wrap text-ink-2">{status.message}</p> : null}
          {pollError || actionError ? <p role="alert" className="t-meta mt-2 whitespace-pre-wrap text-error">{actionError || pollError}</p> : null}
          {status?.conflicts.length ? (
            <section aria-label="Sync conflicts" className="mt-3">
              <p className="t-meta mb-2 text-ink-2">Choose the version to sync. OmniTex keeps the other version in its local archive.</p>
              <ul className="max-h-[38vh] overflow-y-auto">
                {status.conflicts.map((item) => (
                  <li key={item.id} className="border-t border-line py-2">
                    <p className="t-ui break-all font-mono text-ink">{item.path}</p>
                    {(["local", "remote"] as const).map((side) => (
                      <ConflictSide key={side} side={side} item={item} working={working}
                        choose={() => void change(() => api.resolveSshConflict(projectId, item.id, side))} />
                    ))}
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
          {preserved ? <p className="t-meta mt-2 break-all text-ink-2">Previous version kept at <code>{preserved}</code></p> : null}
          <div className="nx-sheet-foot">
            <Button variant="ghost" disabled={working} onClick={() => void change(() => api.retrySshSync(projectId))}>
              {working ? "Updating…" : status?.state === "offline" ? "Reconnect" : "Sync now"}
            </Button>
            <Button onClick={() => setOpen(false)}>Close</Button>
          </div>
        </Sheet>
      ) : null}
    </>
  );
}
