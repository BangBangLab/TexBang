import { useCallback, useEffect, useRef, useState } from "react";
import api, { ApiError } from "../api";
import { copyText } from "../copy-path";
import type { HtmlSourceMap, PreviewIntent, SourceJump } from "../preview-navigation";
import type { QuickInputRule } from "../quick-input";
import type { PreviewQuickInput, QuickInputSourceAnchor } from "../quick-input-preview";
import { Menu, MenuDivider, MenuHeader, MenuItem } from "../ui/Menu";
import { atPointer, type Wanted } from "../place-menu";
import {
  capturePaperEdit, capturePaperPoint, capturePaperSelection, findPaperTarget, indexPaper, revealPaper,
  sourceAt, type PaperEditPoint, type PaperPoint,
} from "./html-source";
import { iframeScale, waitForFonts, webBuildIdFromPath } from "./html-frame";

type Paper = { doc: Document; path: string };
type Mapping = { paper: Paper; map: HtmlSourceMap; index: ReturnType<typeof indexPaper> } | { paper: Paper; error: string };
type Jump = { kind: "jump"; paper: Paper; point: PaperPoint; send: (jump: SourceJump) => void };
type Edit = { start: PaperEditPoint; end?: PaperEditPoint; selection?: string };
type Insert = {
  kind: "insert"; paper: Paper; frame: HTMLIFrameElement; edit: Edit;
  rule: QuickInputRule; send: PreviewQuickInput["insert"];
};
type Reverse = Jump | Insert;
type Context = { at: Wanted; paper: Paper; frame: HTMLIFrameElement; jump: Jump | null; edit: Edit | null };
const MISSING = "Source mapping is unavailable for this version. Build HTML to update it.";
export type HtmlSyncProps = {
  syncEnabled?: boolean; intent?: PreviewIntent | null; onSourceJump?: (jump: SourceJump) => void;
  quickInput?: PreviewQuickInput;
};

/** The parent reads only the verified, same-origin live frame. The archive stays script-free. */
export default function HtmlSourceSync({ paper, projectId, document: name, syncEnabled = true, intent, onSourceJump, pending, notify, quickInput }: {
  paper: Paper | null; projectId: string; document: string; pending: boolean; notify: (value: string) => void;
} & HtmlSyncProps) {
  const [mapped, setMapped] = useState<Mapping | null>(null);
  const [menu, setMenu] = useState<Context | null>(null);
  const [reverse, setReverse] = useState<Reverse | null>(null);
  const activeReverse = useRef<Reverse | null>(null);
  const latestReverse = useRef<Reverse | null>(null);
  const requestReverse = useCallback((command: Reverse) => {
    activeReverse.current = command;
    latestReverse.current = command;
    setReverse(command);
  }, []);
  const cancelReverse = useCallback(() => {
    if (!activeReverse.current) return;
    activeReverse.current = null;
    setReverse(null);
    notify("");
  }, [notify]);
  const cancelGesture = useCallback(() => {
    latestReverse.current = null;
    cancelReverse();
  }, [cancelReverse]);
  const handled = useRef<PreviewIntent | null>(null);
  const latest = useRef(intent);
  const jump = useRef(onSourceJump);
  const input = useRef(quickInput);
  const displayed = useRef(paper);
  latest.current = syncEnabled ? intent : null;
  jump.current = syncEnabled ? onSourceJump : undefined;
  input.current = quickInput;
  displayed.current = paper;
  const flash = useRef<(() => void) | null>(null);
  const movedAt = useRef(0);
  const followedEdit = useRef(0);

  useEffect(() => {
    if (!paper) return;
    const build = webBuildIdFromPath(paper.path);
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
      cancelGesture();
    };
    const doc = paper.doc;
    const key = (event: KeyboardEvent) => {
      if (["PageUp", "PageDown", "Home", "End", "ArrowUp", "ArrowDown", " "].includes(event.key)) moved();
    };
    doc.addEventListener("wheel", moved, { passive: true });
    doc.addEventListener("pointerdown", moved, { passive: true });
    doc.addEventListener("keydown", key);
    doc.addEventListener("scroll", cancelGesture, { capture: true, passive: true });
    return () => {
      doc.removeEventListener("wheel", moved); doc.removeEventListener("pointerdown", moved); doc.removeEventListener("keydown", key);
      doc.removeEventListener("scroll", cancelGesture, true);
      cancelGesture(); setMenu(null);
    };
  }, [paper, cancelGesture]);

  useEffect(() => {
    if (syncEnabled && intent && !intent.gentle) { cancelGesture(); setMenu(null); }
  }, [syncEnabled, intent, cancelGesture]);

  useEffect(() => {
    if (!reverse || reverse !== activeReverse.current || reverse.paper !== paper) return;
    if (reverse.kind === "jump" && !syncEnabled) { cancelGesture(); return; }
    if (!mapped || mapped.paper !== paper) {
      notify("Loading the source map for this position…");
      const timeout = window.setTimeout(() => {
        if (activeReverse.current !== reverse) return;
        cancelGesture();
        notify(reverse.kind === "jump"
          ? "The source map is still loading. Try Show this in the source again."
          : "The source map is still loading. Try the insertion again.");
      }, 10000);
      return () => window.clearTimeout(timeout);
    }
    cancelReverse();
    if ("error" in mapped) { notify(mapped.error); return; }
    if (reverse.kind === "jump") {
      const place = sourceAt(reverse.point, mapped.map);
      if (place) reverse.send(place);
      else notify("This place has no source position in the displayed HTML.");
      return;
    }
    const current = () => latestReverse.current === reverse && displayed.current === reverse.paper
      && reverse.frame.isConnected && reverse.frame.contentDocument === reverse.paper.doc
      && Boolean(input.current?.rules.some((rule) => rule.id === reverse.rule.id));
    if (!current()) return;
    const anchor = (point: PaperEditPoint): QuickInputSourceAnchor | null => {
      const jump = sourceAt(point.point, mapped.map);
      return jump ? { jump, text: point.text } : null;
    };
    const start = anchor(reverse.edit.start);
    const end = reverse.edit.end ? anchor(reverse.edit.end) : null;
    if (!start || (reverse.edit.end && !end)) {
      notify("This place has no source position in the displayed HTML.");
      return;
    }
    reverse.send(reverse.rule, {
      document: name, version: `html:${mapped.map.build}`, start, end: end ?? undefined, selection: reverse.edit.selection,
    }, current);
  }, [reverse, mapped, paper, name, syncEnabled, notify, cancelReverse, cancelGesture]);

  useEffect(() => {
    if (!syncEnabled || !mapped || "error" in mapped || mapped.paper !== paper || !paper || !intent || intent.document !== name || handled.current === intent) return;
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
    const fontWait = waitForFonts(doc, 2000);
    void fontWait.promise.then(show);
    return () => { live = false; fontWait.cancel(); };
  }, [mapped, paper, syncEnabled, intent, name, pending, notify]);

  useEffect(() => {
    if (!paper) return;
    const doc = paper.doc;
    const capture = (event: MouseEvent, known?: PaperPoint): Jump | null => {
      if (!jump.current) return null;
      const point = known ?? capturePaperPoint(doc, event);
      // Retain the sender bound to this reader's pairing at the instant of
      // the gesture. An old map cannot send a jump to a newly paired editor.
      return point ? { kind: "jump", point, paper, send: jump.current } : null;
    };
    const doubleClick = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
      const command = capture(event);
      if (command) requestReverse(command);
    };
    const context = (event: MouseEvent) => {
      if (event.defaultPrevented || event.shiftKey) return;
      const frame = doc.defaultView?.frameElement;
      if (!(frame instanceof HTMLIFrameElement)) return;
      const selected = doc.getSelection();
      const selection = selected?.toString();
      const configured = Boolean(input.current?.rules.length);
      if (selection && !configured) return;
      const point = configured && !selection ? capturePaperEdit(doc, event) : null;
      const command = selection ? null : capture(event, point?.point);
      const range = selection && selected?.rangeCount === 1 ? capturePaperSelection(selected.getRangeAt(0)) : null;
      const edit = point ? { start: point } : range ? { ...range, selection } : null;
      if (!command && !edit) return;
      const box = frame.getBoundingClientRect();
      const scale = iframeScale(frame);
      event.preventDefault();
      setMenu({ at: atPointer({
        clientX: box.left + event.clientX * scale,
        clientY: box.top + event.clientY * (box.height / (frame.clientHeight || box.height || 1)),
      }, null, 232), paper, frame, jump: command, edit });
    };
    doc.addEventListener("dblclick", doubleClick); doc.addEventListener("contextmenu", context);
    return () => { doc.removeEventListener("dblclick", doubleClick); doc.removeEventListener("contextmenu", context); };
  }, [paper, requestReverse]);
  return <Menu open={menu !== null} wanted={menu?.at ?? null} onClose={() => setMenu(null)}
    label="HTML source navigation" testid="html-context-menu">
    {syncEnabled && menu?.jump ? (
      <MenuItem onClick={() => { if (menu.jump && menu.paper === paper) requestReverse(menu.jump); setMenu(null); }}>
        Show this in the source
      </MenuItem>
    ) : null}
    {menu?.edit && quickInput?.rules.length ? (
      <>
        {menu.edit.selection ? <MenuItem onClick={() => {
          const value = menu.edit?.selection;
          setMenu(null);
          if (value) void copyText(value).then((ok) => { if (!ok && displayed.current === menu.paper) notify("Could not copy the selection."); });
        }}>Copy</MenuItem> : null}
        {menu.edit.selection || menu.jump ? <MenuDivider /> : null}
        <MenuHeader>Quick Input</MenuHeader>
        {quickInput.rules.map((rule) => <MenuItem key={rule.id} onClick={() => {
          if (menu.edit && menu.paper === paper) requestReverse({
            kind: "insert", paper, frame: menu.frame, edit: menu.edit, rule, send: quickInput.insert,
          });
          setMenu(null);
        }}>{rule.name}</MenuItem>)}
      </>
    ) : null}
  </Menu>;
}
