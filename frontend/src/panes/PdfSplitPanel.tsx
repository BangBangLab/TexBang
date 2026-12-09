import { lazy, Suspense, useEffect, useRef, useState } from "react";
import api, {
  ApiError, type PdfPageCandidate, type PdfSplitChoices,
  type PdfSplitField, type PdfSplitManifest, type PdfSplitSettings, type PdfSplitState,
} from "../api";
import { saveAttachment, stemOf } from "../chrome";
import { PDF_SPLIT_CHANGED, useStore } from "../store";
import { ChipButton, Field, Select } from "../ui/controls";
import PdfSplitTable from "./PdfSplitTable";
import { checksOf, hasBoundary, partForRow } from "./pdf-split-rules";

const PdfSnapshotPage = lazy(() => import("./PdfSnapshotPage"));
type Props = { projectId: string; path: string };
type Draft = { revision: number; settings: PdfSplitSettings };
type Action = "save" | "check" | "zip" | "all" | { rowId: string };
type Selection = { snapshotId: string; choices: PdfSplitChoices };

export default function PdfSplitPanel({ projectId, path }: Props) {
  const [remote, setRemote] = useState<PdfSplitState | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [checked, setChecked] = useState<PdfSplitManifest | null>(null);
  const [selected, setSelected] = useState<Selection | null>(null);
  const [preview, setPreview] = useState<{ snapshotId: string; page: number } | null>(null);
  const [acceptedOld, setAcceptedOld] = useState("");
  const [previous, setPrevious] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [fieldError, setFieldError] = useState<{ id: string; field: PdfSplitField; message: string } | null>(null);
  const [notice, setNotice] = useState("");
  const [refresh, setRefresh] = useState(0);
  const operation = useRef<AbortController | null>(null);
  const previewHost = useRef<HTMLDivElement>(null);
  const stamp = useStore((s) => s.builds[path]?.pdfStamp ?? 0);
  const edited = useStore((s) => s.builds[path]?.stale ?? false);

  useEffect(() => () => { operation.current?.abort(); }, []);
  useEffect(() => {
    function changed(event: Event) {
      const change = (event as CustomEvent<{ projectId: string; document?: string }>).detail;
      if (change.projectId === projectId && (!change.document || change.document === path)) {
        setRefresh((value) => value + 1);
      }
    }
    window.addEventListener(PDF_SPLIT_CHANGED, changed);
    return () => window.removeEventListener(PDF_SPLIT_CHANGED, changed);
  }, [projectId, path]);

  useEffect(() => {
    if (busy) return;
    const controller = new AbortController();
    api.pdfSplitSettings(projectId, path, controller.signal).then((next) => {
      if (!controller.signal.aborted && next.document === path) setRemote(next);
    }).catch((problem: Error) => { if (!controller.signal.aborted) setError(problem.message); });
    return () => controller.abort();
  }, [projectId, path, refresh, busy, stamp, edited]);

  const config = draft?.settings ?? remote?.settings;
  const conflict = Boolean(draft && remote && draft.revision !== remote.revision);
  const report = checked && remote && checked.revision === remote.revision &&
    (!remote.latest || remote.latest.exportId === checked.exportId || checked.issues.length > 0 ||
      selected?.snapshotId === checked.snapshotId || acceptedOld === checked.snapshotId) ? checked : remote?.latest;
  const stale = Boolean(report && (report.stale || remote?.stale || edited || previous));
  const choices = selected?.snapshotId === report?.snapshotId ? selected?.choices : undefined;

  function change(settings: PdfSplitSettings) {
    if (!remote) return;
    setDraft({ revision: draft?.revision ?? remote.revision, settings });
    if (config && settings.cuts !== config.cuts) {
      const oldCuts = new Map(config.cuts.map((cut) => [cut.id, JSON.stringify(cut)]));
      if (settings.cuts.length !== oldCuts.size || settings.cuts.some((cut) => oldCuts.get(cut.id) !== JSON.stringify(cut))) {
        setSelected(null);
      }
    }
    setAcceptedOld("");
    setError("");
    setFieldError(null);
    setNotice("");
  }

  function choose(patch: PdfSplitChoices) {
    if (!report) return;
    setSelected({ snapshotId: report.snapshotId, choices: { ...choices, ...patch } });
    setNotice("");
  }

  async function act(action: Action, snapshotId?: string, explicitOld = false) {
    if (!remote || !config || conflict || operation.current) return;
    const controller = new AbortController();
    const signal = controller.signal;
    operation.current = controller;
    setBusy(action === "save" ? "Saving settings…" : action === "check" ? "Checking pages…" : "Preparing download…");
    setError("");
    setFieldError(null);
    setNotice("");
    try {
      let state = remote;
      if (draft) {
        const settings = { ...config, checks: checksOf(config), cuts: config.cuts.map((cut) => ({ ...cut, enabled: cut.enabled !== false })) };
        state = await api.savePdfSplitSettings(projectId, path, draft.revision, settings, signal);
        signal.throwIfAborted();
        setRemote(state);
        setDraft(null);
      }
      if (action === "save" && !report) { setNotice("Settings saved."); return; }

      let version = report;
      const reuse = version?.rows && !draft && version.revision === state.revision &&
        (!stale || acceptedOld === version.snapshotId) && !selected && action !== "check" && action !== "save";
      if (!reuse) {
        const useDisplayed = action === "save" || (!stale && (draft || !version?.rows)) ||
          (action !== "check" && version?.snapshotId === acceptedOld);
        const snapshot = snapshotId || (action !== "check" ? selected?.snapshotId : undefined)
          || (useDisplayed ? version?.snapshotId : undefined);
        const answers = snapshot && selected?.snapshotId === snapshot ? selected.choices : undefined;
        version = await api.preparePdfSplit(projectId, path, state.revision, snapshot, answers, signal);
        signal.throwIfAborted();
        if (version.document !== path) throw new Error("The server returned a different document.");
        setChecked(version);
        setRemote({ ...state, latest: version, stale: version.stale });
        setPrevious("");
        setAcceptedOld(explicitOld || (snapshot && acceptedOld === snapshot) ? version.snapshotId : "");
        // Accepted decisions now belong to this snapshot on the server. A later
        // edit only submits its new answers, so another tab's decisions survive.
        setSelected(null);
      }
      if (action === "save") { setNotice("Settings saved."); return; }
      if (action === "check" || !version) return;
      if (!version.parts.length || version.issues.some((issue) => issue.blocking !== false)) {
        setNotice("Review the split points before downloading the parts.");
        return;
      }
      if (action === "zip") {
        if (!version.zipUrl) throw new Error("There are no separate parts to ZIP.");
        await saveAttachment(version.zipUrl, "papers.zip", signal);
      } else {
        const requested = action === "all" ? null : partForRow(version, action.rowId);
        const parts = action === "all" ? version.parts : requested ? [requested] : [];
        if (!parts.length) throw new Error("This part changed. Check its new page range first.");
        for (const part of parts) await saveAttachment(part.url, part.name, signal);
        if (action === "all") setNotice("Downloads requested. If your browser limits multiple files, use Download ZIP.");
      }
    } catch (e) {
      if (signal.aborted) return;
      if (e instanceof ApiError && e.detail?.cutId && e.detail.field) {
        setFieldError({ id: e.detail.cutId, field: e.detail.field, message: e.message });
      } else {
        setError(e instanceof Error ? e.message : "The PDF request failed.");
      }
      if (e instanceof ApiError && e.detail?.code === "compile_failed") {
        setPrevious(e.detail.previousSnapshotId || "");
      }
      if (e instanceof ApiError && e.status === 410) {
        setChecked(null); setSelected(null); setPrevious(""); setAcceptedOld(""); setPreview(null);
      }
    } finally {
      if (!signal.aborted) { operation.current = null; setBusy(""); }
    }
  }

  function showPage(page: number) {
    if (report) {
      setPreview({ snapshotId: report.snapshotId, page });
      requestAnimationFrame(() => previewHost.current?.scrollIntoView?.({ block: "nearest" }));
    }
  }
  const sameRules = Boolean(report && remote && !draft && report.revision === remote.revision);
  // A saved check or name can be previewed against the same measured pages.
  // Replacing a boundary invalidates those ranges until the new settings are checked.
  const sameBoundaries = !draft || draft.settings.cuts === remote?.settings.cuts ||
    Boolean(remote && JSON.stringify(draft.settings.cuts) === JSON.stringify(remote.settings.cuts));
  const measure = report && remote && report.revision === remote.revision && !conflict && sameBoundaries && report.rows ? report : null;
  const canExport = Boolean(sameRules && report?.parts.length && !report.issues.some((issue) => issue.blocking !== false));
  const automaticBody = report?.body.mode ? report.body.mode === "automatic" : !config?.cuts.some(hasBoundary);
  const activePreview = preview && report && preview.snapshotId === report.snapshotId ? preview.page : null;
  return (
    <div className="nx-split-content" aria-label={`PDF settings for ${path}`} aria-busy={Boolean(busy)}>
      <h4 className="nx-split-title">Split PDF &amp; check body pages</h4>
      {!config && !error ? <p role="status">Loading saved settings…</p> : null}
      {config ? (
        <fieldset aria-label="Split settings" className="nx-split-fields" disabled={Boolean(busy)}>
          <PdfSplitTable config={config} stem={stemOf(path)} report={measure} conflict={conflict} fieldError={fieldError}
            onChange={change} onDownload={(rowId) => void act({ rowId })} />
          {conflict ? <div role="alert" className="nx-split-warning">
            Settings changed in another window. <ChipButton onClick={() => { setDraft(null); setError(""); setSelected(null); }}>Use saved settings</ChipButton>
            <ChipButton onClick={() => { if (remote) setDraft({ revision: remote.revision, settings: config }); }}>Keep my edits</ChipButton>
          </div> : null}
          <div className="nx-split-toolbar" role="group" aria-label="PDF actions">
            <ChipButton tone="surface" disabled={!draft || conflict} onClick={() => void act("save")}>Save settings</ChipButton>
            <ChipButton tone="surface" disabled={conflict} onClick={() => void act("check")}>Check current PDF</ChipButton>
            {config.cuts.some((cut) => cut.enabled !== false && hasBoundary(cut)) || (report?.parts.length ?? 0) > 1 ? <>
              <ChipButton tone="surface" disabled={conflict || (sameRules && (!canExport || !report?.zipUrl))} onClick={() => void act("zip")}>Download ZIP</ChipButton>
              <ChipButton tone="surface" disabled={conflict || (sameRules && !canExport)} onClick={() => void act("all")}>Download all PDFs</ChipButton>
            </> : null}
          </div>
          <details className="nx-split-help"><summary>Check syntax</summary>
            Pages per row. Use 12 or =12 for exactly 12, &lt;=12 for a limit, or 1~2 for a range.
            Combine conditions with &amp; (and) or a comma (or). Leave blank to skip.
          </details>
        </fieldset>
      ) : null}
      {busy || notice ? <p role="status">{busy || notice}</p> : null}
      {error ? <div role="alert" className="text-error">{error}
        {!remote ? <ChipButton onClick={() => { setError(""); setRefresh((value) => value + 1); }}>Retry</ChipButton> : null}
      </div> : null}
      {report ? <div className="nx-split-result">
        <p className="nx-split-version">Last successful PDF · {report.totalPages} {report.totalPages === 1 ? "page" : "pages"}
          {report.builtAt ? ` · ${new Date(report.builtAt * 1000).toLocaleString()}` : ""}
          {stale ? " · source changed or build failed" : ""}
          {!sameRules ? " · settings changed" : !report.rows ? " · check to measure each row" : ""}</p>
        <div className="nx-doc-chips">
          <ChipButton onClick={() => showPage(1)}>Preview this PDF</ChipButton>
          {stale && acceptedOld !== report.snapshotId ? <ChipButton disabled={Boolean(busy) || conflict}
            onClick={() => void act("check", previous || report.snapshotId, true)}>Use last successful PDF</ChipButton> : null}
        </div>
        {sameRules ? <>
          <fieldset aria-label="Confirm pages" className="nx-split-fields" disabled={Boolean(busy)}>
            {report.issues.map((issue, index) => <div className="nx-split-issue" key={issue.cutId + issue.kind + index}>
              <p><strong>{issue.cutId === "first" ? "First PDF" : `Cut ${(config?.cuts.findIndex((c) => c.id === issue.cutId) ?? -1) + 1}`}</strong> · {issue.message}</p>
              {issue.kind === "occurrence" ? <label>Source occurrence
                <Select value={choices?.occurrences?.[issue.cutId] ?? ""} onChange={(event) =>
                  choose({ occurrences: { ...choices?.occurrences, [issue.cutId]: event.target.value } })}>
                  <option value="">Choose a location</option>
                  {issue.candidates.map((c) => <option key={c.key} value={c.key}>{locationOf(c)}</option>)}
                </Select>
              </label> : null}
              {issue.candidates.map((c) => <div key={c.key} className="nx-split-candidate">
                <span title={c.evidence}>{locationOf(c)}</span>
                {c.page !== null ? <ChipButton title={locationOf(c)} onClick={() => showPage(c.page!)}>Preview page {c.page}</ChipButton> : null}
              </div>)}
              {issue.kind === "shared" ? <label>Include the shared page in
                <Select value={choices?.sharedPages?.[issue.cutId] ?? ""} onChange={(event) =>
                  choose({ sharedPages: { ...choices?.sharedPages, [issue.cutId]: event.target.value as "previous" | "next" } })}>
                  <option value="">Choose a part</option><option value="previous">Preceding part</option><option value="next">New part</option>
                </Select>
              </label> : null}
              {issue.kind === "unresolved" || issue.kind === "occurrence" || issue.kind === "shared" ?
                <ChipButton onClick={() => config && change({ ...config, cuts: config.cuts.map((c) => c.id === issue.cutId
                  ? { id: c.id, kind: "page", after: 0, enabled: c.enabled !== false } : c) })}>Set a physical cut instead</ChipButton> : null}
            </div>)}
            {automaticBody && (report.body.basis === "ambiguous" || report.body.basis === "manual") ? (
              <details className="nx-split-manual" open={report.body.basis === "ambiguous" ? true : undefined}>
                <summary>Confirm the last body page</summary>
                {report.body.candidates.map((c) => <div key={c.key} className="nx-split-candidate">
                  <span>{locationOf(c)}</span> {c.page ? <ChipButton onClick={() => showPage(c.page!)}>Preview page {c.page}</ChipButton> : null}
                </div>)}
                <label>Last physical page of the body
                  <Field type="number" min={1} max={report.totalPages} step={1}
                    value={choices?.lastBodyPage ?? ""} placeholder={String(report.body.lastBodyPage ?? "")}
                    onChange={(e) => choose({ lastBodyPage: e.target.value ? e.target.valueAsNumber : undefined })} />
                </label>
              </details>
            ) : null}
            {choices ? <ChipButton disabled={choices.lastBodyPage !== undefined &&
              (!Number.isInteger(choices.lastBodyPage) || choices.lastBodyPage < 1 || choices.lastBodyPage > report.totalPages)}
              onClick={() => void act("check", report.snapshotId, stale)}>Apply to this PDF</ChipButton> : null}
          </fieldset>
          {canExport ? <ul className="nx-split-outputs" aria-label="Output files">
            {report.parts.map((part) => <li key={part.id}><span>{part.name}</span>
              <span>{part.from === part.to ? "Page " + part.from : "Pages " + part.from + "–" + part.to}</span></li>)}
          </ul> : null}
        </> : null}
        {activePreview !== null ? <div ref={previewHost}><Suspense fallback={<p role="status">Opening PDF preview…</p>}>
          <PdfSnapshotPage key={report.fullUrl} url={report.fullUrl} page={activePreview} total={report.totalPages}
            onPage={showPage} onClose={() => setPreview(null)} />
        </Suspense></div> : null}
      </div> : previous ? <ChipButton disabled={Boolean(busy) || conflict} onClick={() => void act("check", previous, true)}>
        Use last successful PDF
      </ChipButton> : null}
    </div>
  );
}

function locationOf(c: PdfPageCandidate) {
  return [c.file && `${c.file}:${c.line}`, c.title, c.page ? `page ${c.page}` : "page unknown"].filter(Boolean).join(" · ");
}
