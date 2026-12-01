import { Suspense, lazy, useEffect, useRef, useState } from "react";
import api, { captureToken, countOf, engineOf, limitsOf, shellEscapeOf } from "../api";
import { connect, disconnect, set, useStore } from "../store";
import Boundary from "../Boundary";
import Logo from "../Logo";
import type { PageWindowRequest } from "../page-window";
import { bindReaderBuildShortcut, readerBuildHint } from "../reader-build-shortcut";
import { hiddenOf } from "../warning-shape";
import { ChipButton } from "../ui/controls";

/** A second monitor follows the document and format its opener selected.
 * PDF uses the project's compile events; HTML subscribes only to that document's web builds. */
const Pdf = lazy(() => import("./Pdf"));
const HtmlPreview = lazy(() => import("./HtmlPreview"));

export default function PageWindow({ request }: { request: PageWindowRequest }) {
  const [state, setState] = useState<"opening" | "open" | string>("opening");
  const [documentPath, setDocumentPath] = useState("");
  const [pdfError, setPdfError] = useState("");
  const [pdfPending, setPdfPending] = useState(false);
  const buildButton = useRef<HTMLButtonElement>(null);
  const format = request.format ?? "pdf";
  const projectName = useStore((s) => s.projectName);
  const previews = useStore((s) => s.previews);

  useEffect(() => bindReaderBuildShortcut(document, buildButton), []);

  useEffect(() => {
    captureToken();
    let stopped = false;
    (async () => {
      try {
        const project = await api.open(request.projectId);
        if (stopped) return;
        const previewed: string[] = (project as any).previews ?? [];
        const visible: string = (project as any).visible || previewed[0] || "";
        const showing = request.document || visible;
        const available = format === "html" ? [...previewed, ...(project.candidates ?? [])] : previewed;
        if (!showing || !available.includes(showing)) {
          setState("This document is no longer available for preview.");
          return;
        }
        set({
          projectId: request.projectId,
          projectName: project.name ?? "",
          tree: project.tree,
          previews: previewed,
          activePreview: showing,
          candidates: (project as any).candidates ?? [],
          owners: (project as any).owners ?? {},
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
            notShared: Array.isArray((project as any).notShared) ? (project as any).notShared : [],
            notSharedDefaults: (project as any).notSharedDefaults !== false,
            hiddenWarnings: hiddenOf((project as any).hiddenWarnings),
          },
        });
        setDocumentPath(showing);
        if (format === "pdf") connect(request.projectId);
        document.title = `${showing.split("/").pop() || project.name} · NextTex`;
        setState("open");
        if (format === "pdf" && project.autocompile !== false) {
          api.compile(request.projectId, false, showing, "page").catch(() => undefined);
        }
      } catch (error: any) {
        if (!stopped) setState(error?.message || "That project could not be opened.");
      }
    })();
    return () => {
      stopped = true;
      if (format === "pdf") disconnect();
    };
  }, [request.projectId, request.document, format]);

  if (state !== "open") {
    return (
      <div className="flex h-full items-center justify-center bg-surface-2" data-testid="page-window-state">
        <p className="t-meta text-ink-2">{state === "opening" ? "Opening the page" : state}</p>
      </div>
    );
  }
  return (
    <div className="flex h-full flex-col bg-surface-2" data-testid="page-window">
      {/* The title row: 36 px on the second surface with no rule, like
          the pane headers, the mark, the project at 500 and the document
          in the third ink. */}
      <div className="flex h-9 shrink-0 items-center gap-3 bg-surface-2 px-3">
        <Logo />
        <span className="t-ui min-w-0 truncate font-medium text-ink">{projectName}</span>
        <span className="t-meta min-w-0 truncate text-ink-3" data-testid="page-window-document">
          {documentPath}
        </span>
        <span className="t-meta text-ink-3">{format.toUpperCase()}</span>
        {format === "pdf" && previews.includes(documentPath) ? (
          <ChipButton ref={buildButton} {...readerBuildHint} className="ml-auto" disabled={pdfPending} onClick={async () => {
            setPdfPending(true);
            setPdfError("");
            try { await api.compile(request.projectId, false, documentPath); }
            catch (error) { setPdfError(error instanceof Error ? error.message : "Could not build PDF."); }
            finally { setPdfPending(false); }
          }}>{pdfPending ? "Building PDF…" : "Build PDF"}</ChipButton>
        ) : null}
      </div>
      {pdfError ? <p role="alert" className="px-3 text-error">{pdfError}</p> : null}
      <div className="relative flex min-h-0 flex-1 flex-col">
        <Boundary>
          <Suspense fallback={<div className="h-full bg-surface-2" />}>
            {format === "html" ? (
              <HtmlPreview key={documentPath} projectId={request.projectId} document={documentPath} readerBuildButton={buildButton} />
            ) : previews.includes(documentPath) ? (
              <Pdf document={documentPath} handleRef={() => undefined} onNavigate={() => undefined} />
            ) : <p className="m-auto t-meta">This document is no longer being previewed.</p>}
          </Suspense>
        </Boundary>
      </div>
    </div>
  );
}
