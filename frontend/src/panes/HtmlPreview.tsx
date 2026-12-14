import HighlightLayer from "../highlights/HighlightLayer";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import api, { type WebsiteBuild } from "../api";
import type { Theme } from "../appearance";
import { chooseHtmlTheme, useHtmlAppearance, websiteThemeUrl, type HtmlTheme } from "../html-appearance";
import { useLatestRef } from "../hooks/useStableHooks";
import { pick, usePick } from "../i18n";
import { bindReaderBuildShortcut, readerBuildHint } from "../reader-build-shortcut";
import { ChipButton, Segmented, type SegmentedOption } from "../ui/controls";
import { captureHtmlPlace, restoreHtmlPlace, transferHtmlPlace, type HtmlBookmark } from "./html-place";
import { applyHtmlZoom, bindHtmlZoom } from "./html-zoom";
import HtmlSourceSync, { type HtmlSyncProps } from "./HtmlSourceSync";

type Status = {
  document: string;
  building: boolean;
  stale: boolean;
  error: string;
  result: WebsiteBuild | null;
};

/** Both the editor and a standalone reader subscribe to the same document's builds. */
export default function HtmlPreview({ projectId, document, beforeBuild, readerBuildButton, bookmark, onAvailable, onBuildPhase, ...sync }: {
  projectId: string;
  document: string;
  beforeBuild?: () => Promise<unknown> | undefined;
  readerBuildButton?: RefObject<HTMLButtonElement | null>;
  bookmark?: HtmlBookmark;
  onAvailable?: (ready: boolean) => void;
  onBuildPhase?: (phase: "start" | "done" | "failed") => void;
} & HtmlSyncProps) {
  const t = usePick();
  const [status, setStatus] = useState<Status | null>(null);
  const [disconnected, setDisconnected] = useState(false);
  const [pending, setPending] = useState(false);
  const [requestError, setRequestError] = useState("");
  const [sourceNotice, setSourceNotice] = useState("");
  const { preference, theme } = useHtmlAppearance();
  const mounted = useRef(true);
  const onBuildPhaseRef = useLatestRef(onBuildPhase);
  const onAvailableRef = useLatestRef(onAvailable);

  useEffect(() => {
    mounted.current = true;
    const query = new URLSearchParams({ document });
    const source = new EventSource(`/api/projects/${encodeURIComponent(projectId)}/web-preview/events?${query}`);
    let wasBuilding = false;
    source.onmessage = (message) => {
      const next: Status = JSON.parse(message.data);
      if (next.document !== document) return;
      if (next.building !== wasBuilding) {
        onBuildPhaseRef.current?.(next.building ? "start" : next.result && !next.error && !next.stale ? "done" : "failed");
        wasBuilding = next.building;
      }
      setStatus(next);
      setDisconnected(false);
      setRequestError("");
    };
    source.onerror = () => setDisconnected(true);
    return () => { mounted.current = false; source.close(); };
  }, [projectId, document, onBuildPhaseRef]);

  async function rebuild() {
    setPending(true);
    setRequestError("");
    try {
      await beforeBuild?.();
      const result = await api.buildWebsite(projectId, document);
      if (mounted.current) {
        setStatus((current) => current?.result ? current :
          { document, building: false, stale: false, error: "", result });
      }
    } catch (error) {
      if (mounted.current) setRequestError(error instanceof Error ? error.message : pick("无法构建 HTML。", "Could not build HTML."));
    } finally {
      if (mounted.current) setPending(false);
    }
  }

  const building = pending || Boolean(status?.building);
  const error = requestError || status?.error;
  const result = status?.result;
  const hasPaper = Boolean(result);
  useEffect(() => {
    onAvailableRef.current?.(hasPaper);
    return () => onAvailableRef.current?.(false);
  }, [hasPaper, onAvailableRef]);
  const themes: SegmentedOption<HtmlTheme>[] = [
    { value: "auto", label: t("默认", "Default") },
    { value: "light", label: t("浅色", "Light") },
    { value: "dark", label: t("深色", "Dark") },
  ];
  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="html-preview">
      <div className="flex min-h-8 flex-wrap items-center gap-2 px-3 py-1 t-meta">
        <ChipButton ref={readerBuildButton} {...(readerBuildButton && readerBuildHint)}
          disabled={building} onClick={rebuild} data-testid="html-rebuild">
          {building ? t("正在构建 HTML…", "Building HTML…") : t("构建 HTML", "Build HTML")}
        </ChipButton>
        <span role="status" className="empty:sr-only">{disconnected ? t("HTML 预览连接已断开，正在重连…", "HTML preview disconnected. Reconnecting…") :
          status?.stale && result ? t("当前显示上次构建结果", "Showing the last build") : result?.warnings}</span>
        <Segmented label={t("HTML 外观", "HTML appearance")} value={preference} size="sm" options={themes}
          onChange={chooseHtmlTheme} className="ml-auto" />
        {error ? <span role="alert" className="max-h-20 overflow-auto whitespace-pre-wrap text-error">{error}</span> : null}
        {(sync.syncEnabled || sync.quickInput?.rules.length) && sourceNotice ? <span role="status">{sourceNotice}</span> : null}
      </div>
      {result ? (
        <PaperPreview path={result.preview} title={t(`${document} 的 HTML 预览`, `HTML preview of ${document}`)}
          projectId={projectId} sourceDocument={document} notify={setSourceNotice}
          pending={Boolean(status?.building || pending || (status?.stale && sync.intent?.gentle)) && !error} {...sync}
          theme={theme} readerBuildButton={readerBuildButton} bookmark={bookmark} />
      ) : (
        <div className="flex flex-1 items-center justify-center text-ink-2 t-meta">
          {building
            ? t("正在准备页面…", "Preparing the page…")
            : status
              ? t("构建此文档以查看其 HTML 预览。", "Build this document to see its HTML.")
              : t("正在打开 HTML 预览…", "Opening the HTML preview…")}
        </div>
      )}
    </div>
  );
}

type PaperProps = {
  path: string; title: string; theme: Theme; readerBuildButton?: RefObject<HTMLButtonElement | null>;
};

function isPaper(doc: Document | null, path: string): doc is Document {
  // History can leave the frame after its URL commits but before the
  // parser has created the root that owns its scroll position.
  if (!doc?.documentElement || !doc.location) return false;
  const url = new URL(path, window.location.href);
  return doc.location.origin === url.origin && doc.location.pathname === url.pathname;
}

function PaperPreview({ path, bookmark, projectId, sourceDocument, notify, pending, intent, syncEnabled, onSourceJump, quickInput, ...props }: PaperProps & HtmlSyncProps & {
  bookmark?: HtmlBookmark; projectId: string; sourceDocument: string; notify: (text: string) => void; pending: boolean;
}) {
  const [visible, setVisible] = useState(path);
  const [paper, setPaper] = useState<{ doc: Document; path: string } | null>(null);
  const current = useRef<HTMLIFrameElement>(null);
  const incoming = useRef<HTMLIFrameElement>(null);
  const returnFocus = useRef(false);
  const stopWaiting = useRef<(() => void) | null>(null);
  const resume = useRef(bookmark?.place);
  const zoom = useRef(bookmark?.zoom ?? 1);
  useLayoutEffect(() => paper ? bindHtmlZoom(paper.doc, zoom) : undefined, [paper]);
  useLayoutEffect(() => {
    if (!bookmark) return;
    // The layout cleanup can still read the attached iframe on any switch.
    return () => {
      const doc = current.current?.contentDocument ?? null;
      if (!isPaper(doc, visible)) return;
      bookmark.zoom = zoom.current;
      // Switching away again before fonts settle should keep the last
      // reading position, unless the reader has already moved this paper.
      if (resume.current && !doc.documentElement.scrollTop && !doc.location.hash) return;
      bookmark.place = captureHtmlPlace(doc);
    };
  }, [bookmark, visible]);
  useLayoutEffect(() => () => stopWaiting.current?.(), [path]);
  useLayoutEffect(() => {
    if (returnFocus.current && document.activeElement === document.body) current.current?.focus({ preventScroll: true });
    returnFocus.current = false;
  }, [visible]);

  async function showLoaded(frame: HTMLIFrameElement) {
    const saved = frame === current.current ? resume.current : undefined;
    const doc = frame.contentDocument;
    if (!isPaper(doc, path)) return;
    applyHtmlZoom(doc, zoom.current);
    if (!saved && frame === current.current) {
      setPaper({ doc, path });
      return;
    }
    if (!saved && frame !== incoming.current) return;
    const initialScroll = doc.documentElement.scrollTop;
    if (doc.fonts) {
      // Ask for layout before observing ready: the hidden paper may not have
      // requested its webfonts yet, even when the iframe has fired load.
      doc.documentElement.getBoundingClientRect();
      stopWaiting.current?.();
      await new Promise<void>((resolve) => {
        // A stalled font must not keep a complete HTML build hidden indefinitely.
        const timer = window.setTimeout(finish, 2000);
        function finish() {
          if (stopWaiting.current !== finish) return;
          stopWaiting.current = null;
          window.clearTimeout(timer);
          resolve();
        }
        stopWaiting.current = finish;
        void doc.fonts.ready.then(finish, finish);
      });
    }
    if (!isPaper(doc, path)) return;
    if (saved) {
      if (frame !== current.current || doc !== frame.contentDocument) return;
      resume.current = undefined;
      if (!doc.location.hash && doc.documentElement.scrollTop === initialScroll) restoreHtmlPlace(doc, saved);
      setPaper({ doc, path });
      return;
    }
    // Another SSE result or a document switch may have retired this frame.
    if (frame !== incoming.current || doc !== frame.contentDocument) return;
    // The reader may have zoomed the outgoing page while this one was loading.
    applyHtmlZoom(doc, zoom.current);
    const previous = current.current;
    const from = previous?.contentDocument ?? null;
    // Sample at handoff: the reader can still scroll or follow a TOC link
    // while the new paper and its fonts load. A new explicit fragment wins.
    if (isPaper(from, visible) && !doc.location.hash) transferHtmlPlace(from, doc);
    returnFocus.current = previous === document.activeElement;
    setVisible(path);
    setPaper({ doc, path });
  }

  return (
    <div className="relative min-h-0 flex-1">
      {paper && <HighlightLayer projectId={projectId} name={sourceDocument} paper={paper.doc}
        version={paper.path} dark={props.theme === "dark"} />}
      {syncEnabled || quickInput?.rules.length ? (
        <HtmlSourceSync projectId={projectId} document={sourceDocument} paper={paper} syncEnabled={Boolean(syncEnabled)}
          intent={intent} onSourceJump={onSourceJump} quickInput={quickInput}
          pending={pending || path !== visible} notify={notify} />
      ) : null}
      {(path === visible ? [visible] : [visible, path]).map((build) => (
        <PaperFrame key={build} path={build} {...props} active={build === visible}
          frame={build === visible ? current : incoming} onReady={showLoaded} />
      ))}
    </div>
  );
}

function PaperFrame({ path, title, theme, readerBuildButton, active, frame, onReady }: PaperProps & {
  active: boolean; frame: RefObject<HTMLIFrameElement | null>; onReady: (element: HTMLIFrameElement) => void;
}) {
  // Each frame loads its immutable URL once. A theme change paints the open paper in place.
  const [src] = useState(() => websiteThemeUrl(path, theme, true));
  const applyTheme = useCallback(() => {
    const root = frame.current?.contentDocument?.documentElement;
    if (root) root.dataset.theme = theme;
  }, [frame, theme]);
  useLayoutEffect(applyTheme, [applyTheme]);
  useEffect(() => {
    const element = frame.current;
    if (!element || !readerBuildButton) return;
    let unbind: (() => void) | undefined;
    const onLoad = () => {
      unbind?.();
      const doc = element.contentDocument;
      unbind = doc ? bindReaderBuildShortcut(doc, readerBuildButton) : undefined;
    };
    onLoad();
    element.addEventListener("load", onLoad);
    return () => {
      element.removeEventListener("load", onLoad);
      unbind?.();
    };
  }, [frame, readerBuildButton]);
  return (
    <iframe ref={frame} title={active ? title : undefined} src={src}
      onLoad={(event) => { applyTheme(); onReady(event.currentTarget); }}
      aria-hidden={active ? undefined : true} inert={!active} tabIndex={active ? undefined : -1}
      sandbox="allow-same-origin" referrerPolicy="no-referrer"
      style={{ colorScheme: theme, backgroundColor: "Canvas" }}
      className={`absolute inset-0 size-full border-0${active ? "" : " pointer-events-none opacity-0"}`}
      data-testid={active ? "html-document" : undefined} />
  );
}
