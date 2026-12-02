import { lazy, Suspense, useEffect, useId, useRef, useState } from "react";
import api, {
  ApiError, type PdfCut, type PdfPageCandidate, type PdfPart, type PdfSplitChoices,
  type PdfSplitManifest, type PdfSplitSettings, type PdfSplitState,
} from "../api";
import { saveAttachment, stemOf } from "../chrome";
import { PDF_SPLIT_CHANGED, useStore } from "../store";
import { ChipButton, Field, Select } from "../ui/controls";

const PdfSnapshotPage = lazy(() => import("./PdfSnapshotPage"));
type Props = { projectId: string; path: string };
type Draft = { revision: number; settings: PdfSplitSettings };
type Action = "save" | "check" | "zip" | "all" | PdfPart;
type Selection = { snapshotId: string; choices: PdfSplitChoices; pending: boolean };

export default function PdfSplitPanel({ projectId, path }: Props) {
  const [open, setOpen] = useState(false);
  const [visited, setVisited] = useState(false);
  const id = useId();
  return (
    <div className="nx-split">
      <ChipButton tone="surface" aria-expanded={open} aria-controls={id} data-testid="pdf-split-toggle"
        onClick={() => { setVisited(true); setOpen(!open); }}>
        <span aria-hidden="true">{open ? "▾" : "▸"}</span> Split PDF &amp; check body pages
      </ChipButton>
      <div id={id} hidden={!open}>
        {visited ? <SplitEditor projectId={projectId} path={path} open={open} /> : null}
      </div>
    </div>
  );
}

function SplitEditor({ projectId, path, open }: Props & { open: boolean }) {
  const [remote, setRemote] = useState<PdfSplitState | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [checked, setChecked] = useState<PdfSplitManifest | null>(null);
  const [selected, setSelected] = useState<Selection | null>(null);
  const [preview, setPreview] = useState<{ snapshotId: string; page: number } | null>(null);
  const [acceptedOld, setAcceptedOld] = useState("");
  const [previous, setPrevious] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [refresh, setRefresh] = useState(0);
  const operation = useRef<AbortController | null>(null);
  const previewHost = useRef<HTMLDivElement>(null);
  const stamp = useStore((s) => s.builds[path]?.pdfStamp ?? 0);
  const edited = useStore((s) => s.builds[path]?.stale ?? false);

  useEffect(() => () => { operation.current?.abort(); }, []);
  useEffect(() => {
    if (!open) return;
    function changed(event: Event) {
      const change = (event as CustomEvent<{ projectId: string; document?: string }>).detail;
      if (change.projectId === projectId && (!change.document || change.document === path)) {
        setRefresh((value) => value + 1);
      }
    }
    window.addEventListener(PDF_SPLIT_CHANGED, changed);
    return () => window.removeEventListener(PDF_SPLIT_CHANGED, changed);
  }, [projectId, path, open]);

  useEffect(() => {
    if (!open || busy) return;
    const controller = new AbortController();
    api.pdfSplitSettings(projectId, path, controller.signal).then((next) => {
      if (!controller.signal.aborted && next.document === path) setRemote(next);
    }).catch((problem: Error) => { if (!controller.signal.aborted) setError(problem.message); });
    return () => controller.abort();
  }, [projectId, path, open, refresh, busy, stamp, edited]);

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
    setSelected(null);
    setAcceptedOld("");
    setError("");
    setNotice("");
  }

  function choose(patch: PdfSplitChoices) {
    if (!report) return;
    setSelected({ snapshotId: report.snapshotId, choices: { ...choices, ...patch }, pending: true });
    setNotice("");
  }

  async function act(action: Action, snapshotId?: string, explicitOld = false) {
    if (!remote || !config || conflict || operation.current) return;
    const controller = new AbortController();
    const signal = controller.signal;
    operation.current = controller;
    setBusy(action === "save" ? "Saving settings…" : action === "check" ? "Checking pages…" : "Preparing download…");
    setError("");
    setNotice("");
    try {
      let state = remote;
      if (draft) {
        state = await api.savePdfSplitSettings(projectId, path, draft.revision, config, signal);
        signal.throwIfAborted();
        setRemote(state);
        setDraft(null);
      }
      if (action === "save") { setNotice("Settings saved."); return; }

      let version = report;
      const reuse = version && !draft && version.revision === state.revision &&
        (!stale || acceptedOld === version.snapshotId) && !selected?.pending && action !== "check";
      if (!reuse) {
        const snapshot = snapshotId || (action !== "check" && selected?.pending ? selected.snapshotId : undefined);
        const answers = snapshot && selected?.snapshotId === snapshot ? selected.choices : undefined;
        version = await api.preparePdfSplit(projectId, path, state.revision, snapshot, answers, signal);
        signal.throwIfAborted();
        if (version.document !== path) throw new Error("The server returned a different document.");
        setChecked(version);
        setRemote({ ...state, latest: version, stale: version.stale });
        setPrevious("");
        setAcceptedOld(explicitOld || (snapshot && acceptedOld === snapshot) ? version.snapshotId : "");
        setSelected(answers ? { snapshotId: version.snapshotId, choices: answers, pending: false } : null);
      }
      if (action === "check" || !version) return;
      if (!version.zipUrl || version.parts.length < 2 || version.issues.length) {
        setNotice("Review the split points before downloading the parts.");
        return;
      }
      if (action === "zip") {
        await saveAttachment(version.zipUrl, "papers.zip", signal);
      } else {
        const parts = action === "all" ? version.parts : version.parts.filter((part) => part.cutId === action.cutId);
        if (!parts.length) throw new Error("This part changed. Check its new page range first.");
        for (const part of parts) await saveAttachment(part.url, part.name, signal);
        if (action === "all") setNotice("Downloads requested. If your browser limits multiple files, use Download ZIP.");
      }
    } catch (e) {
      if (signal.aborted) return;
      setError(e instanceof Error ? e.message : "The PDF request failed.");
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
  const activePreview = preview && report && preview.snapshotId === report.snapshotId ? preview.page : null;
  return (
    <div className="nx-split-content" aria-label={`PDF settings for ${path}`} aria-busy={Boolean(busy)}>
      {!config && !error ? <p role="status">Loading saved settings…</p> : null}
      {config ? (
        <fieldset aria-label="Split settings" className="nx-split-fields" disabled={Boolean(busy)}>
          <SplitRules config={config} stem={stemOf(path)} onChange={change} />
          {conflict ? <div role="alert" className="nx-split-warning">
            Settings changed in another window. <ChipButton onClick={() => { setDraft(null); setError(""); setSelected(null); }}>Use saved settings</ChipButton>
            <ChipButton onClick={() => { if (remote) setDraft({ revision: remote.revision, settings: config }); }}>Keep my edits</ChipButton>
          </div> : null}
          <div className="nx-doc-chips">
            <ChipButton disabled={!draft || conflict} onClick={() => void act("save")}>Save settings</ChipButton>
            <ChipButton disabled={conflict} onClick={() => void act("check")}>Check current PDF</ChipButton>
          </div>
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
          {!sameRules ? " · settings changed" : ""}</p>
        <div className="nx-doc-chips">
          <ChipButton onClick={() => showPage(1)}>Preview this PDF</ChipButton>
          {stale && acceptedOld !== report.snapshotId ? <ChipButton disabled={Boolean(busy) || conflict}
            onClick={() => void act("check", previous || report.snapshotId, true)}>Use last successful PDF</ChipButton> : null}
        </div>
        {sameRules ? <>
          <BodyCount report={report} />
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
              {issue.candidates.map((c) => <div key={c.key}>
                {issue.kind !== "occurrence" ? <span title={c.evidence}>{locationOf(c)} </span> : null}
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
                  ? { id: c.id, kind: "page", after: 0 } : c) })}>Set a physical cut instead</ChipButton> : null}
            </div>)}
            {report.body.basis === "ambiguous" || report.body.basis === "manual" ? (
              <details className="nx-split-manual" open={report.body.basis === "ambiguous" ? true : undefined}>
                <summary>Confirm the last body page</summary>
                {report.body.candidates.map((c) => <div key={c.key}>
                  <span>{locationOf(c)}</span> {c.page ? <ChipButton onClick={() => showPage(c.page!)}>Preview page {c.page}</ChipButton> : null}
                </div>)}
                <label>Last physical page of the body
                  <Field type="number" min={1} max={report.totalPages} step={1}
                    value={choices?.lastBodyPage ?? ""} placeholder={String(report.body.lastBodyPage ?? "")}
                    onChange={(e) => choose({ lastBodyPage: e.target.value ? e.target.valueAsNumber : undefined })} />
                </label>
              </details>
            ) : null}
            {choices && selected?.pending ? <ChipButton disabled={choices.lastBodyPage !== undefined &&
              (!Number.isInteger(choices.lastBodyPage) || choices.lastBodyPage < 1 || choices.lastBodyPage > report.totalPages)}
              onClick={() => void act("check", report.snapshotId, stale)}>Apply to this PDF</ChipButton> : null}
          </fieldset>
          {report.zipUrl && report.parts.length > 1 && !report.issues.length ? <div className="nx-split-downloads">
            {report.parts.map((part) => <div className="nx-split-part" key={part.id}>
              <ChipButton title={`Download ${part.name}`} disabled={Boolean(busy)} onClick={() => void act(part)}>{part.name}</ChipButton>
              <span>{part.from === part.to ? `Page ${part.from}` : `Pages ${part.from}–${part.to}`}</span>
            </div>)}
            <div className="nx-doc-chips">
              <ChipButton disabled={Boolean(busy)} onClick={() => void act("zip")}>Download ZIP</ChipButton>
              <ChipButton disabled={Boolean(busy)} onClick={() => void act("all")}>Download all PDFs</ChipButton>
            </div>
          </div> : null}
        </> : null}
        {activePreview !== null && open ? <div ref={previewHost}><Suspense fallback={<p role="status">Opening PDF preview…</p>}>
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

function BodyCount({ report }: { report: PdfSplitManifest }) {
  const { lastBodyPage, limit, overBy, basis } = report.body;
  const exceeded = overBy !== null && overBy > 0;
  return <p role="status" className={exceeded ? "nx-split-over" : "nx-split-count"}>
    {lastBodyPage === null ? "Body page count needs confirmation" :
      `Body ${lastBodyPage}${limit > 0 ? ` / ${limit}` : ""} pages${exceeded ? `, ${overBy} over the limit` : ""}`}
    {lastBodyPage !== null ? <small>{basis === "manual" ? "Confirmed for this PDF" :
      basis === "entire" ? "Whole document" : "Includes the last physical page with body text"}</small> : null}
  </p>;
}

function SplitRules({ config, stem, onChange }: { config: PdfSplitSettings; stem: string; onChange: (next: PdfSplitSettings) => void }) {
  const { cuts, names, bodyLimit } = config;
  const fileName = (key: string, value: string) => onChange({ ...config, names: { ...names, [key]: value } });
  const update = (key: string, cut: PdfCut) => onChange({ ...config, cuts: cuts.map((c) => c.id === key ? cut : c) });
  function add(kind: PdfCut["kind"]) {
    const id = `cut-${crypto.getRandomValues(new Uint32Array(2)).join("-")}`;
    const cut: PdfCut = kind === "page" ? { id, kind, after: 0 } : { id, kind, marker: "\\appendix" };
    onChange({ ...config, cuts: [...cuts, cut] });
  }
  function remove(id: string) {
    const kept = { ...names };
    delete kept[id];
    onChange({ ...config, names: kept, cuts: cuts.filter((cut) => cut.id !== id) });
  }
  return <>
    <label>Body page limit <Field type="number" min={0} step={1} value={bodyLimit || ""} placeholder="No limit"
      onChange={(e) => onChange({ ...config, bodyLimit: Number(e.target.value) })} /></label>
    {cuts.length ? <label>First PDF name <Field value={names.first ?? ""} placeholder={`${stem}.pdf`}
      onChange={(e) => fileName("first", e.target.value)} /></label> : null}
    {cuts.map((cut, index) => <div className="nx-split-rule" key={cut.id}>
      <div className="nx-split-rule-head"><strong>Cut {index + 1}</strong><ChipButton aria-label={`Remove cut ${index + 1}`}
        onClick={() => remove(cut.id)}>Remove</ChipButton></div>
      {cut.kind === "page" ? <label>After physical page <Field type="number" min={0} step={1} placeholder="0 = no cut"
        value={cut.after || ""} onChange={(e) => update(cut.id, { ...cut, after: Number(e.target.value) })} /></label> :
        <label title="Match a LaTeX command or label, for example /appendix or \label{extra}">Source marker <Field value={cut.marker} placeholder="\\label{appendix}" spellCheck={false}
          onChange={(e) => update(cut.id, { ...cut, marker: e.target.value })} /></label>}
      <label>New PDF name <Field value={names[cut.id] ?? ""}
        placeholder={cut.kind === "marker" && /^[\\/]appendix$/.test(cut.marker.trim()) ? "appendix.pdf" : `${stem}.part${index + 2}.pdf`}
        onChange={(e) => fileName(cut.id, e.target.value)} /></label>
    </div>)}
    <div className="nx-doc-chips">
      <ChipButton onClick={() => add("page")}>Add page cut</ChipButton>
      <ChipButton onClick={() => add("marker")}>Add source marker</ChipButton>
    </div>
  </>;
}
