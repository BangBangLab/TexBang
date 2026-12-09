import { useId, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import type { PdfCut, PdfSplitField, PdfSplitManifest, PdfSplitRow, PdfSplitSettings } from "../api";
import { IconButton } from "../ui/Button";
import { ChipButton, Input, Pressable, Select } from "../ui/controls";
import { DownloadIcon, TrashIcon } from "../ui/icons";
import { checksOf, cutOf, hasBoundary, pageCheck } from "./pdf-split-rules";

type Props = {
  config: PdfSplitSettings; stem: string; report?: PdfSplitManifest | null;
  onChange: (settings: PdfSplitSettings) => void; onDownload: (id: string) => void; conflict: boolean;
  fieldError: { id: string; field: PdfSplitField; message: string } | null;
};
type Move = { id: string; target: number; pointerId?: number };
const cutTypes = {
  page: ["Pg", "Physical page"], references: ["Ref", "References"],
  appendix: ["App", "Appendix"], marker: ["TeX", "Custom source marker"],
};

function CellValue({ label, value, placeholder, field, invalid, feedback, onChange }: {
  label: string; value: string; placeholder: string; field: string; invalid?: boolean;
  feedback: string; onChange: (value: string) => void;
}) {
  return <Input type="text" className="nx-split-value" aria-label={label} aria-invalid={invalid || undefined}
    aria-describedby={feedback} spellCheck={false} data-field={field} value={value} placeholder={placeholder}
    onChange={(event) => onChange(event.currentTarget.value)} />;
}

export default function PdfSplitTable({ config, stem, report, onChange, onDownload, conflict, fieldError }: Props) {
  const [picker, setPicker] = useState(false);
  const [moving, setMoving] = useState<Move | null>(null);
  const move = useRef<Move | null>(null);
  const table = useRef<HTMLTableElement>(null);
  const pickerId = useId();
  const moveHint = useId();
  const feedbackId = useId();
  const checks = checksOf(config);
  const { cuts, names } = config;

  function updateCut(cut: PdfCut) {
    onChange({ ...config, cuts: cuts.map((item) => item.id === cut.id ? cut : item) });
  }
  function add(kind: PdfCut["kind"]) {
    const id = "cut-" + crypto.getRandomValues(new Uint32Array(2)).join("-");
    onChange({ ...config, cuts: [...cuts, cutOf(kind, id)] });
    setPicker(false);
  }
  function remove(id: string) {
    const keptNames = { ...names }, keptChecks = { ...checks };
    delete keptNames[id];
    delete keptChecks[id];
    onChange({ ...config, cuts: cuts.filter((cut) => cut.id !== id), names: keptNames, checks: keptChecks });
  }
  function position(next: Move | null) {
    move.current = next;
    setMoving(next);
  }
  function finish(reorder: boolean) {
    const current = move.current;
    position(null);
    if (!current || !reorder) return;
    const before = cuts.findIndex((cut) => cut.id === current.id);
    if (before < 0 || before === current.target || !cuts[current.target]) return;
    const next = cuts.slice();
    const [cut] = next.splice(before, 1);
    next.splice(current.target, 0, cut);
    onChange({ ...config, cuts: next });
    if (current.pointerId === undefined) {
      requestAnimationFrame(() => {
        const row = Array.from(table.current?.tBodies[0].rows ?? []).find((tr) => tr.dataset.ruleId === current.id);
        row?.querySelector<HTMLButtonElement>(".nx-split-handle")?.focus();
      });
    }
  }
  function pointerStart(event: PointerEvent<HTMLButtonElement>, cut: PdfCut, index: number) {
    if (event.button !== 0 || event.isPrimary === false || move.current) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    position({ id: cut.id, target: index, pointerId: event.pointerId });
  }
  function pointerMove(event: PointerEvent<HTMLButtonElement>) {
    const current = move.current, body = table.current?.tBodies[0];
    if (!current || current.pointerId !== event.pointerId || !body) return;
    const rows = Array.from(body.rows).slice(1);
    const hit = rows.findIndex((row) => event.clientY < row.getBoundingClientRect().bottom);
    const target = hit < 0 ? rows.length - 1 : hit;
    if (target !== current.target) position({ ...current, target });
  }
  function keyMove(event: KeyboardEvent<HTMLButtonElement>, cut: PdfCut, index: number) {
    if (event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return;
    const current = move.current;
    if (event.key === " " || event.key === "Enter") {
      event.preventDefault();
      if (event.repeat) return;
      if (!current) position({ id: cut.id, target: index });
      else if (current.id === cut.id) finish(true);
    } else if (current?.id === cut.id && current.pointerId === undefined) {
      if (event.key === "ArrowUp" || event.key === "ArrowDown") {
        event.preventDefault();
        position({ ...current, target: Math.max(0, Math.min(cuts.length - 1, current.target + (event.key === "ArrowUp" ? -1 : 1))) });
      } else if (event.key === "Escape") { event.preventDefault(); finish(false); }
    }
  }
  const measured = new Map(report?.rows?.map((entry) => [entry.id, entry]));
  const parts = new Map(report?.parts.map((part) => [part.id, part]));
  const rows = [null, ...cuts];
  const blocked = report?.issues.some((issue) => issue.blocking !== false) ?? false;
  return <>
    <span className="sr-only" id={moveHint}>Press Space to pick up, use the arrow keys to move, then Enter to place or Escape to cancel.</span>
    <span className="sr-only" role="status">{moving ? "Move to Cut " + (moving.target + 1) : ""}</span>
    <div className="nx-split-table-wrap" role="region" aria-label="PDF split rules">
      <table ref={table} className="nx-split-table" data-testid="pdf-split-table">
        <colgroup>{["id", "type", "split", "name", "check", "cut", "action", "action"].map((name, index) =>
          <col key={index} className={"nx-scol-" + name} />)}</colgroup>
        <thead><tr><th scope="col" aria-label="Row" />
          {["Type", "Split", "Name", "Check", "Cut"].map((heading) => <th scope="col" key={heading}><span>{heading}</span></th>)}
          <th scope="col" aria-label="Download" /><th scope="col" aria-label="Delete" /></tr></thead>
        <tbody>{rows.map((cut, index) => {
          const id = cut?.id ?? "first", label = cut ? "Cut " + index : "Body";
          const row = measured.get(id);
          const part = row?.partId ? parts.get(row.partId) : undefined;
          const active = !cut || hasBoundary(cut);
          const enabled = cut?.enabled !== false;
          const expression = checks[id] ?? "";
          const issue = report?.issues.find((item) => item.cutId === id);
          const bad = fieldError?.id === id ? fieldError.field : null;
          const feedback = feedbackId + "-" + id;
          const defaultName = !cut ? stem + ".pdf" : cut.kind === "appendix" || (cut.kind === "marker" && /^[\\/]appendix$/.test(cut.marker.trim()))
            ? "appendix.pdf" : cut.kind === "references" ? "references.pdf" : stem + ".part" + (index + 1) + ".pdf";
          const status = row?.check === expression ? row.status : pageCheck(expression, row?.pages ?? null);
          const target = Boolean(moving && moving.target === index - 1 && moving.id !== id);
          return <tr key={id} data-rule-id={id} data-drop-target={target || undefined}>
            <th scope="row" aria-label={label}>{cut ? <Pressable className="nx-split-handle" aria-label={"Move " + label}
              aria-describedby={moveHint} aria-pressed={moving?.id === id} title={"Move " + label}
              onPointerDown={(event) => pointerStart(event, cut, index - 1)} onPointerMove={pointerMove}
              onPointerUp={(event) => { if (move.current?.pointerId === event.pointerId) finish(true); }}
              onPointerCancel={() => finish(false)} onLostPointerCapture={(event) => { if (move.current?.pointerId === event.pointerId) finish(false); }}
              onKeyDown={(event) => keyMove(event, cut, index - 1)}
              onBlur={() => { if (move.current?.id === id && move.current.pointerId === undefined) finish(false); }}>
              Cut{index}
            </Pressable> : <span className="nx-split-id">Body</span>}
              <div id={feedback} className="nx-split-row-note">
                <small className="nx-split-summary" data-merged={(!enabled && active) || undefined}>
                  <RowCheck row={row} active={active} expression={expression} status={status} />
                  {!enabled && active ? <span className="nx-split-merged">
                    {part ? <>Merged into <span className="nx-split-merged-name" title={part.name}>{part.name}</span></> : "Merged file pending"}
                  </span> : null}
                </small>
                {issue ? <small className={issue.kind === "name" ? "nx-split-over" : "nx-split-flag"}>{issue.message}</small> : null}
                {bad ? <small role="alert" className="nx-split-over">{fieldError?.message}</small> : null}
              </div>
            </th>
            <td>{cut ? <div className="nx-split-type"><span aria-hidden="true">{cutTypes[cut.kind][0]}</span>
              <Select aria-label={label + " type"} title={cutTypes[cut.kind][1]} value={cut.kind}
              onChange={(event) => updateCut(cutOf(event.target.value as PdfCut["kind"], id, enabled))}>
              {Object.entries(cutTypes).map(([kind, [, text]]) => <option value={kind} key={kind}>{text}</option>)}
            </Select></div> : <span className="nx-split-body-type">Body</span>}</td>
            <td>{cut?.kind === "page" ? <Input type="number" inputMode="numeric" min={0} step={1} value={cut.after || ""}
              aria-label={"After physical page for " + label} aria-describedby={feedback} aria-invalid={bad === "split" || undefined}
              placeholder="0" title="After physical page (0 skips this rule)"
              onChange={(event) => updateCut({ ...cut, after: Number(event.target.value) })} /> :
              cut?.kind === "marker" ? <CellValue label={"Source marker for " + label} field="split" invalid={bad === "split"}
                value={cut.marker} placeholder="\label{…}" feedback={feedback} onChange={(marker) => updateCut({ ...cut, marker })} /> :
              cut ? <span className="nx-split-auto" title={"Detected from the document's " + cutTypes[cut.kind][1].toLowerCase()}>Auto</span> : null}
            </td>
            <td><CellValue label={label + " name"} field="name" invalid={bad === "name" || issue?.kind === "name"}
              value={names[id] ?? ""} placeholder={part && enabled && !names[id] ? part.name : defaultName} feedback={feedback}
              onChange={(name) => onChange({ ...config, names: { ...names, [id]: name } })} />
            </td>
            <td><CellValue label={label + " check"} field="check" invalid={bad === "check" || status === "invalid"}
              value={expression} placeholder={cut ? "1~2" : "<=12"} feedback={feedback}
              onChange={(check) => onChange({ ...config, checks: { ...checks, [id]: check } })} />
            </td>
            <td className="nx-split-action">{cut ? <label className="nx-split-check-target"><Input type="checkbox" aria-label={"Split PDF at " + label}
              checked={enabled} aria-describedby={feedback} aria-invalid={bad === "cut" || undefined}
              onChange={(event) => updateCut({ ...cut, enabled: event.target.checked })} /></label> : null}</td>
            <td className="nx-split-action"><IconButton label={part ? "Download " + part.name + " for " + label : "Download PDF for " + label}
              disabled={conflict || !active || blocked || Boolean(report && !part) || (!enabled && !part)} onClick={() => onDownload(id)}>
              <DownloadIcon />
            </IconButton></td>
            <td className="nx-split-action">{cut ? <IconButton label={"Delete " + label} onClick={() => remove(id)}><TrashIcon /></IconButton> : null}</td>
          </tr>;
        })}</tbody>
      </table>
    </div>
    <div className="nx-split-add">
      <ChipButton tone="surface" onClick={() => add("page")}>Add Page Cut</ChipButton>
      <ChipButton tone="surface" aria-expanded={picker} aria-controls={pickerId} onClick={() => setPicker(!picker)}>Add Source Marker</ChipButton>
    </div>
    {picker ? <div className="nx-split-presets" role="group" aria-label="Source marker type" id={pickerId}
      onKeyDown={(event) => { if (event.key === "Escape") setPicker(false); }}>
      <ChipButton onClick={() => add("references")}>References</ChipButton>
      <ChipButton onClick={() => add("appendix")}>Appendix</ChipButton>
      <ChipButton onClick={() => add("marker")}>Custom marker</ChipButton>
    </div> : null}
  </>;
}

function RowCheck({ row, active, expression, status }: {
  row?: PdfSplitRow; active: boolean; expression: string; status: PdfSplitRow["status"];
}) {
  if (status === "invalid") return <span role="status" className="nx-split-over">Invalid check</span>;
  if (!active) return <span>Skipped</span>;
  if (!row && !expression.trim()) return null;
  if (row?.pages == null) return <span>{row ? "Pending confirmation" : "Not checked yet"}</span>;
  const { from, to, pages } = row;
  const range = from == null || to == null ? "" : from === to ? String(from) : from + "–" + to;
  const unit = pages === 1 ? " page" : " pages";
  const limit = status === "fail" ? /^<=\s*([0-9]+)$/.exec(expression.trim()) : null;
  return <span className={status === "fail" ? "nx-split-over" : "nx-split-count"}>
    {range ? <><span className="nx-split-range-prefix">{from === to ? "p. " : "pp. "}</span>{range}<span className="nx-split-separator"> · </span></> : null}
    {pages}<span className="nx-split-unit">{unit}</span><span className="nx-split-short-unit" aria-hidden="true" />
    {status === "pass" || status === "fail" ? <><span className="nx-split-separator"> · </span>
      {status === "pass" ? <span className="nx-split-pass">Passed</span> : "Failed"}</> : null}
    {limit ? " · " + (pages - Number(limit[1])) + " over the limit" : null}
  </span>;
}
