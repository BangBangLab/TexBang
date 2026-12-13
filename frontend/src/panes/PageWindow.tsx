import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import api, { captureToken, countOf, engineOf, limitsOf, shellEscapeOf } from "../api";
import { connect, disconnect, get, set, useStore } from "../store";
import Boundary from "../Boundary";
import Logo from "../Logo";
import { pageWindowRequest, pageWindowUrl, type PageWindowRequest, type PreviewFormat } from "../page-window";
import { bindReaderBuildShortcut, readerBuildHint } from "../reader-build-shortcut";
import { useReaderFollow } from "../reader-follow";
import type { PreviewIntent } from "../preview-navigation";
import { hiddenOf } from "../warning-shape";
import { ChipButton, ChipToggle } from "../ui/controls";
import { useHtmlBookmark } from "./html-bookmarks";
import type { PagePlace } from "./left-off";
import TopRightControls from "./TopRightControls";
import { pick, usePick } from "../i18n";

const Pdf = lazy(() => import("./Pdf"));
const HtmlPreview = lazy(() => import("./HtmlPreview"));

/** A second monitor follows one document; only its current format subscribes to builds. */
export default function PageWindow({ request }: { request: PageWindowRequest }) {
  const t = usePick();
  const { projectId } = request;
  const [state, setState] = useState("opening");
  const [documentPath, setDocumentPath] = useState(request.document);
  const [format, setFormat] = useState<PreviewFormat>(request.format ?? "pdf");
  const [pdfError, setPdfError] = useState("");
  const [pdfPending, setPdfPending] = useState(false);
  const buildButton = useRef<HTMLButtonElement>(null);
  const bookmark = useHtmlBookmark(projectId, documentPath);
  const pdfPlace = useRef<PagePlace | null>(null);
  const switched = useRef(false);
  const formatGeneration = useRef(0);
  const projectName = useStore((s) => s.projectName);
  const pdfAvailable = useStore((s) => s.previews.includes(documentPath));
  const candidate = useStore((s) => s.candidates.includes(documentPath));
  const follow = useReaderFollow(projectId, documentPath);
  const [previousFormatIntent, setPreviousFormatIntent] = useState<PreviewIntent | null>(null);
  const intent = follow.intent === previousFormatIntent ? null : follow.intent;
  const generation = formatGeneration.current;

  const showFormat = useCallback((next: PreviewFormat) => {
    if (next === format) return;
    if (format === "html") follow.buildPhase("failed");
    // The other viewer restores its own bookmark. A fresh editor command,
    // including one received while its lazy module loads, is still delivered.
    setPreviousFormatIntent(follow.intent);
    switched.current = true;
    formatGeneration.current++;
    setFormat(next);
  }, [format, follow.intent, follow.buildPhase]);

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
        document.title = `${showing.split("/").pop() || project.name} · TexBang`;
        setState("open");
      } catch (error) {
        if (!stopped) setState(error instanceof Error ? error.message : pick("无法打开该项目。", "That project could not be opened."));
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
    catch (error) { setPdfError(error instanceof Error ? error.message : pick("PDF 编译失败。", "Could not build PDF.")); }
    finally { setPdfPending(false); }
  }

  async function enablePdf() {
    setPdfPending(true);
    setPdfError("");
    try {
      const { previews, candidates, owners } = await api.addPreview(projectId, documentPath);
      set({ previews, candidates, owners });
    } catch (error) { setPdfError(error instanceof Error ? error.message : pick("无法启用 PDF 预览。", "Could not enable the PDF preview.")); }
    finally { setPdfPending(false); }
  }

  return (
    <div className="flex h-full flex-col bg-surface-2" data-testid="page-window">
      <div className="flex min-h-9 shrink-0 flex-wrap items-center gap-x-2 gap-y-1 bg-surface-2 px-2 py-1 sm:gap-x-3 sm:px-3">
        <Logo />
        <span className="t-ui min-w-0 max-w-[30%] truncate font-medium text-ink sm:max-w-none" title={projectName}>{projectName}</span>
        <span className="t-meta min-w-0 max-w-full flex-1 truncate text-ink-3" title={documentPath} data-testid="page-window-document">
          {documentPath}
        </span>
        <span data-highlight-slot="" className="flex shrink-0 items-center" />
        <nav aria-label={t("预览格式", "Preview format")} className="nx-segmented ml-auto shrink-0" data-size="sm">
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
        {state === "open" && documentPath && (
          <ChipToggle variant="segment" className="shrink-0" pressed={follow.enabled} onChange={follow.toggle}
            title={t("使阅读窗口跟随源码编辑器", "Sync this reader with its source editor")}>{t("跟随编辑器", "Follow editor")}</ChipToggle>
        )}
        {state === "open" && format === "pdf" && pdfAvailable ? (
          <ChipButton ref={buildButton} {...readerBuildHint} className="shrink-0" disabled={pdfPending} onClick={buildPdf}>
            {pdfPending ? t("正在编译 PDF…", "Building PDF…") : t("编译 PDF", "Build PDF")}
          </ChipButton>
        ) : null}
        <TopRightControls compact />
      </div>
      {follow.status === "waiting" || follow.status === "ambiguous" || follow.status === "unsupported" ? (
        <div className="flex shrink-0 flex-wrap items-center gap-x-2 px-3 py-1 t-meta text-ink-2" role="status">
          {follow.status === "ambiguous"
            ? t("多个编辑器已打开此文档。请从希望跟随的编辑器中点击 ↗ 打开阅读窗口。", "Several editors have this document. Open a reader with ↗ from the editor you want to follow.")
            : follow.status === "unsupported"
              ? t("当前浏览器不支持跨标签页同步阅读器。", "This browser cannot connect the reader to another tab.")
              : t("正在等待源码编辑器打开此文档。", "Waiting for the source editor to open this document.")}
          {follow.status === "waiting" && follow.canFindAnother &&
            <ChipButton onClick={follow.findAnother}>{t("查找其他编辑器", "Find another editor")}</ChipButton>}
        </div>
      ) : null}
      {format === "pdf" && pdfError ? <p role="alert" className="px-3 text-error">{pdfError}</p> : null}
      <div className="relative flex min-h-0 flex-1 flex-col">
        {state !== "open" ? (
          <p className="m-auto t-meta text-ink-2" data-testid="page-window-state">{state === "opening" ? t("正在打开页面", "Opening the page") : state}</p>
        ) : !pdfAvailable && !candidate ? (
          <p className="m-auto t-meta text-ink-2" data-testid="page-window-state">{t("此文档已不可预览。", "This document is no longer available for preview.")}</p>
        ) : format === "pdf" && !pdfAvailable ? (
          <div className="m-auto flex flex-col items-center gap-2 px-3 text-center t-meta text-ink-2">
            <p>{t("将此文档添加到项目的 PDF 预览列表中，即可在此编译并阅读。", "Add this document to the project’s PDF previews to build and read it here.")}</p>
            <ChipButton disabled={pdfPending} onClick={enablePdf}>{t("启用 PDF 预览", "Enable PDF preview")}</ChipButton>
          </div>
        ) : (
          <Boundary key={format}>
            <Suspense fallback={<div className="h-full bg-surface-2" />}>
              {format === "html" ? (
                <HtmlPreview key={documentPath} projectId={projectId} document={documentPath}
                  readerBuildButton={buildButton} bookmark={bookmark} syncEnabled={follow.connected}
                  onBuildPhase={follow.buildPhase}
                  intent={intent} onSourceJump={(jump) => {
                    if (generation === formatGeneration.current) follow.reverse(jump);
                  }} />
              ) : <Pdf document={documentPath} readerPlace={pdfPlace} handleRef={() => undefined} intent={intent}
                sourceNavigationEnabled={follow.connected}
                onNavigate={(path, line, hint) => {
                  if (generation === formatGeneration.current) follow.reverse({ document: documentPath, path, line, hint });
                }} />}
            </Suspense>
          </Boundary>
        )}
      </div>
    </div>
  );
}
