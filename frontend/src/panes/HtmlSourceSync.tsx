import { useCallback, useEffect, useRef, useState } from "react";
import api, { ApiError } from "../api";
import type { HtmlSourceMap, PreviewIntent, SourceJump } from "../preview-navigation";
import { Menu, MenuItem } from "../ui/Menu";
import { atPointer, type Wanted } from "../place-menu";
import { capturePaperPoint, findPaperTarget, indexPaper, revealPaper, sourceAt, type PaperPoint } from "./html-source";

type Paper = { doc: Document; path: string };
type Mapping = { paper: Paper; map: HtmlSourceMap; index: ReturnType<typeof indexPaper> } | { paper: Paper; error: string };
type Reverse = { paper: Paper; point: PaperPoint; send: (jump: SourceJump) => void };
const MISSING = "Source mapping is unavailable for this version. Build HTML to update it.";
export type HtmlSyncProps = { syncEnabled?: boolean; intent?: PreviewIntent | null; onSourceJump?: (jump: SourceJump) => void };

/** The parent reads only the verified, same-origin live frame. The archive stays script-free. */
export default function HtmlSourceSync({ paper, projectId, document: name, intent, onSourceJump, pending, notify }: {
  paper: Paper | null; projectId: string; document: string; pending: boolean; notify: (value: string) => void;
} & HtmlSyncProps) {
  const [mapped, setMapped] = useState<Mapping | null>(null);
  const [menu, setMenu] = useState<{ at: Wanted; command: Reverse } | null>(null);
  const [reverse, setReverse] = useState<Reverse | null>(null);
  const activeReverse = useRef<Reverse | null>(null);
  const requestReverse = useCallback((command: Reverse) => {
    activeReverse.current = command;
    setReverse(command);
  }, []);
  const cancelReverse = useCallback(() => {
    if (!activeReverse.current) return;
    activeReverse.current = null;
    setReverse(null);
    notify("");
  }, [notify]);
  const handled = useRef<PreviewIntent | null>(null);
  const latest = useRef(intent);
  const jump = useRef(onSourceJump);
  latest.current = intent; jump.current = onSourceJump;
  const flash = useRef<(() => void) | null>(null);
  const movedAt = useRef(0);
  const followedEdit = useRef(0);

  useEffect(() => {
    if (!paper) return;
    const build = /\/web-builds\/([0-9a-f]{64})\//.exec(paper.path)?.[1];
    const unavailable = (error: string) => {
      setMapped({ paper, error });
      notify(error);
    };
    if (!build) { unavailable(MISSING); return; }
    const request = new AbortController();
    notify("");
    void api.websiteSourceMap(projectId, build, name, request.signal).then((map) => {
      if (request.signal.aborted) return;
      if (map.version !== 1 || map.build !== build || map.document !== name) { unavailable(MISSING); return; }
      setMapped({ paper, map, index: indexPaper(paper.doc) });
    }).catch((error) => {
      if (!request.signal.aborted) unavailable(error instanceof ApiError && error.status === 404
        ? MISSING : "Could not load the source map. Refresh the page to retry.");
    });
    return () => { request.abort(); flash.current?.(); };
  }, [paper, projectId, name, notify]);

  useEffect(() => {
    if (!paper) return;
    const moved = () => {
      movedAt.current = Date.now();
      handled.current = latest.current ?? null;
      flash.current?.();
      setMenu(null);
      cancelReverse();
    };
    const doc = paper.doc;
    const key = (event: KeyboardEvent) => {
      if (["PageUp", "PageDown", "Home", "End", "ArrowUp", "ArrowDown", " "].includes(event.key)) moved();
    };
    doc.addEventListener("wheel", moved, { passive: true });
    doc.addEventListener("pointerdown", moved, { passive: true });
    doc.addEventListener("keydown", key);
    doc.addEventListener("scroll", cancelReverse, { capture: true, passive: true });
    return () => {
      doc.removeEventListener("wheel", moved); doc.removeEventListener("pointerdown", moved); doc.removeEventListener("keydown", key);
      doc.removeEventListener("scroll", cancelReverse, true);
      cancelReverse(); setMenu(null);
    };
  }, [paper, cancelReverse]);

  useEffect(() => {
    if (intent && !intent.gentle) { cancelReverse(); setMenu(null); }
  }, [intent, cancelReverse]);

  useEffect(() => {
    if (!reverse || reverse !== activeReverse.current || reverse.paper !== paper) return;
    if (!mapped || mapped.paper !== paper) {
      notify("Loading the source map for this position…");
      const timeout = window.setTimeout(() => {
        if (activeReverse.current !== reverse) return;
        cancelReverse();
        notify("The source map is still loading. Try Show this in the source again.");
      }, 10000);
      return () => window.clearTimeout(timeout);
    }
    cancelReverse();
    if ("error" in mapped) { notify(mapped.error); return; }
    const place = sourceAt(reverse.point, mapped.map);
    if (place) reverse.send(place);
    else notify("This place has no source position in the displayed HTML.");
  }, [reverse, mapped, paper, notify, cancelReverse]);

  useEffect(() => {
    if (!mapped || "error" in mapped || mapped.paper !== paper || !paper || !intent || intent.document !== name || handled.current === intent) return;
    // A reveal must follow a pending frame swap/bookmark restore, never the
    // other way around. An explicit request on an idle stale build can still
    // use that displayed version's own source map.
    if (pending || (intent.since && (movedAt.current > intent.since || followedEdit.current === intent.since))) return;
    const element = findPaperTarget(mapped.index, mapped.map, intent);
    if (!element) {
      handled.current = intent;
      if (!intent.gentle) notify("This source position has no match in the displayed HTML.");
      return;
    }
    let live = true;
    const show = () => {
      if (!live || latest.current !== intent || handled.current === intent) return;
      handled.current = intent;
      if (intent.gentle && intent.since) followedEdit.current = intent.since;
      flash.current?.();
      flash.current = revealPaper(element, intent);
      notify("");
    };
    const doc = paper.doc;
    // The first frame can be legible before its web fonts settle. Ask for
    // layout before reading FontFaceSet.ready, then bound this one request.
    doc.documentElement.getBoundingClientRect();
    if (!doc.fonts || doc.fonts.status !== "loading") { show(); return; }
    const timeout = window.setTimeout(show, 2000);
    void doc.fonts.ready.then(show, show);
    return () => { live = false; window.clearTimeout(timeout); };
  }, [mapped, paper, intent, name, pending, notify]);

  useEffect(() => {
    if (!paper) return;
    const doc = paper.doc;
    const capture = (event: MouseEvent): Reverse | null => {
      const point = capturePaperPoint(doc, event);
      // Retain the sender bound to this reader's pairing at the instant of
      // the gesture. An old map cannot send a jump to a newly paired editor.
      return point && jump.current ? { point, paper, send: jump.current } : null;
    };
    const doubleClick = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
      const command = capture(event);
      if (command) requestReverse(command);
    };
    const context = (event: MouseEvent) => {
      // Keep the native Copy / link menu for a selection or an explicit Shift-right-click.
      if (event.defaultPrevented || event.shiftKey || doc.getSelection()?.toString()) return;
      const command = capture(event);
      const frame = doc.defaultView?.frameElement;
      if (!command || !frame) return;
      const box = frame.getBoundingClientRect();
      event.preventDefault();
      setMenu({ at: atPointer({
        clientX: box.left + event.clientX * box.width / (frame.clientWidth || box.width || 1),
        clientY: box.top + event.clientY * box.height / (frame.clientHeight || box.height || 1),
      }, null, 232), command });
    };
    doc.addEventListener("dblclick", doubleClick); doc.addEventListener("contextmenu", context);
    return () => { doc.removeEventListener("dblclick", doubleClick); doc.removeEventListener("contextmenu", context); };
  }, [paper, requestReverse]);
  return <Menu open={menu !== null} wanted={menu?.at ?? null} onClose={() => setMenu(null)} label="HTML source navigation">
    <MenuItem onClick={() => { if (menu?.command.paper === paper) requestReverse(menu.command); setMenu(null); }}>Show this in the source</MenuItem>
  </Menu>;
}
