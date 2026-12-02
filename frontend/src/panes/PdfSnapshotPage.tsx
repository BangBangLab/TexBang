import { useEffect, useRef, useState } from "react";
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask } from "pdfjs-dist";
import { ChipButton, Input } from "../ui/controls";

type Props = { url: string; page: number; total: number; onPage: (page: number) => void; onClose: () => void };

/** Only opened on request. All pages in this viewer come from the same immutable PDF. */
export default function PdfSnapshotPage({ url, page, total, onPage, onClose }: Props) {
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);
  const [error, setError] = useState("");
  const [drawn, setDrawn] = useState(0);
  const host = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    let loading: PDFDocumentLoadingTask | undefined;
    async function load() {
      const [pdfjs, { pdfSource }, bytes] = await Promise.all([
        import("pdfjs-dist"), import("./pdf-worker"), (async () => {
          const response = await fetch(url, { credentials: "same-origin", signal: controller.signal });
          if (!response.ok) throw new Error(`Could not open this PDF (HTTP ${response.status}).`);
          return response.arrayBuffer();
        })(),
      ]);
      if (controller.signal.aborted) return;
      loading = pdfjs.getDocument(pdfSource(bytes));
      const document = await loading.promise;
      if (!controller.signal.aborted) setPdf(document);
    }
    void load().catch((e: Error) => { if (!controller.signal.aborted) setError(e.message); });
    return () => {
      controller.abort();
      if (loading) void loading.destroy().catch(() => {});
    };
  }, [url]);

  useEffect(() => {
    if (!pdf || !host.current) return;
    const target = host.current;
    let cancelled = false;
    let rendering: RenderTask | undefined;
    setError("");
    async function draw(document: PDFDocumentProxy) {
      const sheet = await document.getPage(page);
      if (cancelled) return;
      const original = sheet.getViewport({ scale: 1 });
      const pixels = Math.max(400, target.clientWidth * Math.min(window.devicePixelRatio || 1, 2));
      const viewport = sheet.getViewport({ scale: Math.min(pixels / original.width, 1200 / original.height) });
      const canvas = documentCanvas(page, viewport.width, viewport.height);
      rendering = sheet.render({ canvas, viewport });
      await rendering.promise;
      if (!cancelled) { target.replaceChildren(canvas); setDrawn(page); }
    }
    void draw(pdf).catch((e: Error) => { if (!cancelled) setError(e.message); });
    return () => { cancelled = true; rendering?.cancel(); };
  }, [pdf, page]);

  return (
    <section className="nx-split-preview" aria-label={`PDF preview, physical page ${page}`}>
      <div className="nx-doc-chips items-center">
        <ChipButton aria-label="Previous physical page" disabled={page <= 1} onClick={() => onPage(page - 1)}>‹</ChipButton>
        <label>Page <Input type="number" min={1} max={total} value={page} aria-label="Preview physical page"
          onChange={(e) => { const n = e.target.valueAsNumber; if (Number.isInteger(n) && n >= 1 && n <= total) onPage(n); }} /></label>
        <span>of {total}</span>
        <ChipButton aria-label="Next physical page" disabled={page >= total} onClick={() => onPage(page + 1)}>›</ChipButton>
        <ChipButton onClick={onClose}>Close preview</ChipButton>
      </div>
      {error ? <p role="alert" className="text-error">{error}</p> : null}
      {!error && drawn !== page ? <p role="status">Loading page {page}…</p> : null}
      <div ref={host} className="nx-split-canvas" hidden={drawn !== page || Boolean(error)} />
      <a href={`${url}#page=${page}`} target="_blank" rel="noopener noreferrer">Open this PDF at page {page} ↗</a>
    </section>
  );
}

function documentCanvas(page: number, width: number, height: number) {
  const canvas = document.createElement("canvas");
  canvas.width = Math.ceil(width);
  canvas.height = Math.ceil(height);
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", `Physical page ${page}`);
  return canvas;
}
