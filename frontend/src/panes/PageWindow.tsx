import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import api, { captureToken, countOf, engineOf, limitsOf, shellEscapeOf } from "../api";
import { connect, disconnect, get, set, useStore } from "../store";
import Boundary from "../Boundary";
import Logo from "../Logo";
import { pageWindowRequest, pageWindowUrl, type PageWindowRequest, type PreviewFormat } from "../page-window";
import { bindReaderBuildShortcut, readerBuildHint } from "../reader-build-shortcut";
import { hiddenOf } from "../warning-shape";
import { ChipButton } from "../ui/controls";
import type { HtmlBookmark } from "./html-place";
import type { PagePlace } from "./left-off";

const Pdf = lazy(() => import("./Pdf"));
const HtmlPreview = lazy(() => import("./HtmlPreview"));

/** A second monitor follows one document; only its current format subscribes to builds. */
export default function PageWindow({ request }: { request: PageWindowRequest }) {
  const { projectId } = request;
  const [state, setState] = useState("opening");
  const [documentPath, setDocumentPath] = useState(request.document);
  const [format, setFormat] = useState<PreviewFormat>(request.format ?? "pdf");
  const [pdfError, setPdfError] = useState("");
  const [pdfPending, setPdfPending] = useState(false);
  const buildButton = useRef<HTMLButtonElement>(null);
  const bookmark = useRef<HtmlBookmark>({});
  const pdfPlace = useRef<PagePlace | null>(null);
  const switched = useRef(false);
  const projectName = useStore((s) => s.projectName);
  const pdfAvailable = useStore((s) => s.previews.includes(documentPath));
  const candidate = useStore((s) => s.candidates.includes(documentPath));

  const showFormat = useCallback((next: PreviewFormat) => {
    if (next === format) return;
    if (format === "html") bookmark.current.capture?.();
    switched.current = true;
    setFormat(next);
  }, [format]);

  useEffect(() => bindReaderBuildShortcut(document, buildButton), []);
  useEffect(() => {
    const onPopState = () => {
      const route = pageWindowRequest(window.location.search);
      if (route?.projectId !== projectId || (route.document && route.document !== documentPath)) return;
      const next = route.format ?? "pdf";
      if (!route.document && documentPath) {
        history.replaceState(history.state, "", pageWindowUrl(projectId, documentPath, next, window.location));
      }
      showFormat(next);
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, [projectId, documentPath, showFormat]);

  useEffect(() => {
    captureToken();
    let stopped = false;
    (async () => {
      try {
        const project = await api.open(projectId);
        if (stopped) return;
        const previews: string[] = project.previews ?? [];
        const showing: string = request.document || project.visible || previews[0] || "";
        set({
          projectId,
          projectName: project.name ?? "",
          tree: project.tree,
          previews,
          activePreview: showing,
          candidates: project.candidates ?? [],
          owners: project.owners ?? {},
          settings: {
            autocompile: project.autocompile !== false,
            markErrors: project.markErrors !== false,
            markWarnings: project.markWarnings === true,
            engine: engineOf(project.engine),
            shellEscape: shellEscapeOf(project.shellEscape),
            pageLimit: countOf(project.pageLimit),
            blind: project.blind === true,
            pdfa: project.pdfa === true,
            language: typeof project.language === "string" ? project.language : "",
            wordLimits: limitsOf(project.wordLimits),
            keepAllVersions: project.keepAllVersions === true,
            notShared: Array.isArray(project.notShared) ? project.notShared : [],
            notSharedDefaults: project.notSharedDefaults !== false,
            hiddenWarnings: hiddenOf(project.hiddenWarnings),
          },
        });
        setDocumentPath(showing);
        if (showing && !request.document) {
          const currentFormat = pageWindowRequest(window.location.search)?.format ?? "pdf";
          history.replaceState(history.state, "", pageWindowUrl(projectId, showing, currentFormat, window.location));
        }
        document.title = `${showing.split("/").pop() || project.name} · NextTex`;
        setState("open");
      } catch (error) {
        if (!stopped) setState(error instanceof Error ? error.message : "That project could not be opened.");
      }
    })();
    return () => { stopped = true; };
  }, [projectId, request.document]);

  useEffect(() => {
    if (state !== "open" || format !== "pdf" || !documentPath) return;
    let stopped = false;
    connect(projectId);
    const returning = switched.current;
    (async () => {
      let autoBuild = get().settings.autocompile;
      // Project events were closed while reading HTML. Refresh membership without
      // opening the project again or moving the editor's active preview tab.
      if (returning) {
        try {
          const { previews, candidates, owners, autocompile } = await api.documents(projectId);
          if (stopped) return;
          set({ previews, candidates, owners });
          // An editor can turn automatic builds off (or on) while this tab
          // follows only the HTML stream. Only a fresh opt-in starts a build.
          autoBuild = autocompile === true;
        } catch { return; }
      }
      if (!stopped && autoBuild && get().previews.includes(documentPath)) {
        // 'open' reuses a current PDF or joins its build on a format switch.
        void api.compile(projectId, false, documentPath, returning ? "open" : "page").catch(() => undefined);
      }
    })();
    return () => { stopped = true; disconnect(); };
  }, [state, format, projectId, documentPath]);

  async function buildPdf() {
    setPdfPending(true);
    setPdfError("");
    try { await api.compile(projectId, false, documentPath); }
    catch (error) { setPdfError(error instanceof Error ? error.message : "Could not build PDF."); }
    finally { setPdfPending(false); }
  }

  async function enablePdf() {
    setPdfPending(true);
    setPdfError("");
    try {
      const { previews, candidates, owners } = await api.addPreview(projectId, documentPath);
      set({ previews, candidates, owners });
    } catch (error) { setPdfError(error instanceof Error ? error.message : "Could not enable the PDF preview."); }
    finally { setPdfPending(false); }
  }

  return (
    <div className="flex h-full flex-col bg-surface-2" data-testid="page-window">
      <div className="flex h-9 shrink-0 items-center gap-2 bg-surface-2 px-2 sm:gap-3 sm:px-3">
        <Logo />
        <span className="t-ui min-w-0 truncate font-medium text-ink" title={projectName}>{projectName}</span>
        <span className="t-meta min-w-0 truncate text-ink-3" title={documentPath} data-testid="page-window-document">
          {documentPath}
        </span>
        <nav aria-label="Preview format" className="nx-segmented ml-auto shrink-0" data-size="sm">
          {(["pdf", "html"] as const).map((choice) => (
            <a key={choice} className="nx-segment" aria-current={choice === format ? "page" : undefined}
              href={pageWindowUrl(projectId, documentPath, choice, window.location)}
              onClick={(event) => {
                if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                if (choice === format) return;
                history.pushState(null, "", event.currentTarget.href);
                showFormat(choice);
              }}>{choice.toUpperCase()}</a>
          ))}
        </nav>
        {state === "open" && format === "pdf" && pdfAvailable ? (
          <ChipButton ref={buildButton} {...readerBuildHint} className="shrink-0" disabled={pdfPending} onClick={buildPdf}>
            {pdfPending ? "Building PDF…" : "Build PDF"}
          </ChipButton>
        ) : null}
      </div>
      {format === "pdf" && pdfError ? <p role="alert" className="px-3 text-error">{pdfError}</p> : null}
      <div className="relative flex min-h-0 flex-1 flex-col">
        {state !== "open" ? (
          <p className="m-auto t-meta text-ink-2" data-testid="page-window-state">{state === "opening" ? "Opening the page" : state}</p>
        ) : !pdfAvailable && !candidate ? (
          <p className="m-auto t-meta text-ink-2" data-testid="page-window-state">This document is no longer available for preview.</p>
        ) : format === "pdf" && !pdfAvailable ? (
          <div className="m-auto flex flex-col items-center gap-2 px-3 text-center t-meta text-ink-2">
            <p>Add this document to the project’s PDF previews to build and read it here.</p>
            <ChipButton disabled={pdfPending} onClick={enablePdf}>Enable PDF preview</ChipButton>
          </div>
        ) : (
          <Boundary key={format}>
            <Suspense fallback={<div className="h-full bg-surface-2" />}>
              {format === "html" ? (
                <HtmlPreview key={documentPath} projectId={projectId} document={documentPath}
                  readerBuildButton={buildButton} bookmark={bookmark.current} />
              ) : <Pdf document={documentPath} readerPlace={pdfPlace} handleRef={() => undefined} onNavigate={() => undefined} />}
            </Suspense>
          </Boundary>
        )}
      </div>
    </div>
  );
}
