import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import api, { type WebsiteBuild } from "../api";
import type { Theme } from "../appearance";
import { chooseHtmlTheme, useHtmlAppearance, websiteThemeUrl, type HtmlTheme } from "../html-appearance";
import { bindReaderBuildShortcut, readerBuildHint } from "../reader-build-shortcut";
import { ChipButton, Segmented, type SegmentedOption } from "../ui/controls";

const THEMES: SegmentedOption<HtmlTheme>[] = [
  { value: "auto", label: "Follow interface" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
];

type Status = {
  document: string;
  building: boolean;
  stale: boolean;
  error: string;
  result: WebsiteBuild | null;
};

/** Both the editor and a standalone reader subscribe to the same document's builds. */
export default function HtmlPreview({ projectId, document, beforeBuild, readerBuildButton }: {
  projectId: string;
  document: string;
  beforeBuild?: () => Promise<unknown> | undefined;
  readerBuildButton?: RefObject<HTMLButtonElement | null>;
}) {
  const [status, setStatus] = useState<Status | null>(null);
  const [disconnected, setDisconnected] = useState(false);
  const [pending, setPending] = useState(false);
  const [requestError, setRequestError] = useState("");
  const { preference, theme } = useHtmlAppearance();
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    const query = new URLSearchParams({ document });
    const source = new EventSource(`/api/projects/${encodeURIComponent(projectId)}/web-preview/events?${query}`);
    source.onmessage = (message) => {
      const next: Status = JSON.parse(message.data);
      if (next.document !== document) return;
      setStatus(next);
      setDisconnected(false);
      setRequestError("");
    };
    source.onerror = () => setDisconnected(true);
    return () => { mounted.current = false; source.close(); };
  }, [projectId, document]);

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
      if (mounted.current) setRequestError(error instanceof Error ? error.message : "Could not build HTML.");
    } finally {
      if (mounted.current) setPending(false);
    }
  }

  const building = pending || Boolean(status?.building);
  const error = requestError || status?.error;
  const result = status?.result;
  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="html-preview">
      <div className="flex min-h-8 flex-wrap items-center gap-2 px-3 py-1 t-meta">
        <ChipButton ref={readerBuildButton} {...(readerBuildButton && readerBuildHint)}
          disabled={building} onClick={rebuild} data-testid="html-rebuild">
          {building ? "Building HTML…" : "Build HTML"}
        </ChipButton>
        <span role="status" className="empty:sr-only">{disconnected ? "HTML preview disconnected. Reconnecting…" :
          status?.stale && result ? "Showing the last build" : result?.warnings}</span>
        <Segmented label="HTML appearance" value={preference} size="sm" options={THEMES}
          onChange={chooseHtmlTheme} className="ml-auto" />
        {error ? <span role="alert" className="max-h-20 overflow-auto whitespace-pre-wrap text-error">{error}</span> : null}
      </div>
      {result ? (
        <PaperFrame key={result.preview} path={result.preview} title={`HTML preview of ${document}`}
          theme={theme} readerBuildButton={readerBuildButton} />
      ) : (
        <div className="flex flex-1 items-center justify-center text-ink-2 t-meta">
          {building ? "Preparing the page…" : status ? "Build this document to see its HTML." : "Opening the HTML preview…"}
        </div>
      )}
    </div>
  );
}

function PaperFrame({ path, title, theme, readerBuildButton }: {
  path: string; title: string; theme: Theme; readerBuildButton?: RefObject<HTMLButtonElement | null>;
}) {
  const frame = useRef<HTMLIFrameElement>(null);
  // A new build gets a new frame. Within the same build, keep its URL and scroll position.
  const [src] = useState(() => websiteThemeUrl(path, theme, true));
  const applyTheme = useCallback(() => {
    const root = frame.current?.contentDocument?.documentElement;
    if (root) root.dataset.theme = theme;
  }, [theme]);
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
  }, [readerBuildButton]);
  return (
    <iframe ref={frame} title={title} src={src} onLoad={applyTheme}
      sandbox="allow-same-origin" referrerPolicy="no-referrer"
      style={{ colorScheme: theme, backgroundColor: "Canvas" }}
      className="w-full min-h-0 flex-1 border-0" data-testid="html-document" />
  );
}
