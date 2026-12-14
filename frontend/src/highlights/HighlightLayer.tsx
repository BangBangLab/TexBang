import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type PointerEvent as ReactPointer } from "react";
import { createPortal } from "react-dom";
import { IconButton, Button } from "../ui/Button";
import { CheckIcon, CloseIcon, HighlightIcon, LockIcon } from "../ui/icons";
import { Tooltip } from "../ui/Tooltip";
import { useLatestRef } from "../hooks/useStableHooks";
import { iframeScale } from "../panes/html-frame";
import { useStore } from "../store";
import { onFrame } from "../timing";
import { usePick } from "../i18n";
import { htmlSurface, occupied, pdfSurface, placement, restore, type Surface } from "./adapters";
import { capture, contains, dragBox, edges, project, type Edge, type Fragment, type Mark, type Point, type Rect } from "./geometry";
import { emptyComment, undoKey, useCards } from "./cards";
import { afterSelection, binding, setMode, toggleTool, useTool } from "./tool";
import { usePendingCreate, useReview } from "./review";
import "./highlights.css";

type Props = { projectId: string; name: string; dark: boolean };
type Drag = { start: Point; edge?: Edge; box?: Fragment; pointer: number };
const editable = "textarea, input, select, [contenteditable=true], [role=textbox], .xterm";

export default function HighlightLayer({ root, paper, version, ...props }: Props & {
  root?: HTMLElement | null; paper?: Document; version: string;
}) {
  useEffect(() => () => setMode("off"), [props.projectId, props.name]);
  const surface = useMemo(() => paper ? htmlSurface(paper, version) : root ? pdfSurface(root, version) : null,
    [root, paper, version]);
  return surface?.version ? <Reader key={props.projectId + props.name + surface.version} surface={surface} {...props} /> : null;
}

function Reader({ projectId, name, dark, surface }: Props & { surface: Surface }) {
  const t = usePick();
  const tip = useId();
  const { root, paper } = surface;
  const review = useReview(projectId, name, surface);
  const { highlights, canEdit, prepare, layout, send, failure, error, history } = review;
  const mode = useTool();
  const [held, setHeld] = useState(false);
  const drawing = canEdit && (held || mode !== "off");
  const [draft, setDraft] = useState<Rect>();
  const [rebind, setRebind] = useState<{mark: Mark; fragment: number}>();
  useEffect(() => { if (mode !== "once") setRebind(undefined); }, [mode]);
  const drag = useRef<Drag | null>(null);
  const plane = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const last = useRef("");
  const pendingCreate = usePendingCreate(send);
  const active = useRef(false);
  const [tick, update] = useState(0);
  const [slot, setSlot] = useState<Element | null>(null);
  const [area, setArea] = useState<Rect>({ left: 0, top: 0, width: 0, height: 0 });
  const requested = useStore(s => s.openThread);
  const reveal = useRef<string | null>(null);
  if (requested) reveal.current = requested;
  useLayoutEffect(() => {
    if (!layout || !reveal.current) return;
    const selected = highlights.find(m => m.id === reveal.current);
    if (!selected) return;
    reveal.current = null;
    const index = selected.ranges.flatMap(r => r.hits ?? [])[0];
    const hit = layout.boxes[index];
    if (!hit) return;
    surface.reveal(hit);
  }, [requested, layout, highlights, surface]);
  const locked = mode === "locked";
  const focus = () => { active.current = true; plane.current?.focus({ preventScroll: true }); };
  const cards = useCards(review, plane, focus);
  const { open, close, stay, edit } = cards;
  const agents = highlights.filter(m => m.author === "agent");
  const detached = highlights.flatMap(mark => mark.ranges.map((r, fragment) => ({ mark, fragment, r })))
    .filter(({ r }) => r.location === "detached" || (layout && !r.optionalPreview && !r.hits?.length));
  const marked = useMemo(() => new Set(highlights.flatMap(mark => mark.ranges.flatMap(r => r.hits ?? []))),
    [highlights]);
  const boxes = useMemo(() => layout && marked.size ? project(highlights, surface.measure(layout, marked),
    p => restore(p, surface.frame(p.page))) : [],
    [highlights, marked, surface, layout, tick]);
  const current = open && (boxes.find(b => b.mark.id === open.id && b.fragment === open.fragment) ??
    boxes.find(b => b.mark.id === open.id));
  useLayoutEffect(() => {
    const measure = () => {
      const r = root.getBoundingClientRect();
      setArea({ left: r.left, top: r.top, width: r.width, height: r.height });
      setSlot(document.querySelector("[data-highlight-slot]"));
      update(n => n+1);
    };
    measure();
    const schedule = onFrame(measure);
    const observer = new ResizeObserver(schedule);
    observer.observe(root);
    const content = paper?.body ?? root.querySelector('[data-testid="pdf-sheet"]');
    if (content) observer.observe(content);
    const mutation = new MutationObserver(schedule);
    if (content) mutation.observe(content, { attributes: true, attributeFilter: ["style", "class", "data-rotation", "data-spread"] });
    if (paper) mutation.observe(paper.documentElement, { attributes: true, attributeFilter: ["style", "data-theme"] });
    const scroll = paper ?? root;
    scroll.addEventListener("scroll", schedule);
    window.addEventListener("resize", schedule);
    document.addEventListener("pointerup", schedule);
    return () => {
      observer.disconnect(); mutation.disconnect(); schedule.cancel(); stay();
      scroll.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      document.removeEventListener("pointerup", schedule);
    };
  }, [paper, root]);

  // Warm only the preview being read. A build in an idle editor should
  // not trigger geometry work on every keystroke. Errors remain silent
  // until an actual gesture retries the request.
  useEffect(() => {
    if (!canEdit || layout) return;
    const target = paper ?? root;
    let timer = 0;
    const warm = () => { void prepare().catch(() => {}); };
    const reading = () => { if (!timer) timer = window.setTimeout(warm, 300); };
    const tool = button.current;
    tool?.addEventListener("pointerenter", warm);
    target.addEventListener("pointermove", reading, { once: true });
    target.addEventListener("scroll", reading, { once: true });
    return () => {
      window.clearTimeout(timer);
      tool?.removeEventListener("pointerenter", warm);
      target.removeEventListener("pointermove", reading);
      target.removeEventListener("scroll", reading);
    };
  }, [canEdit, layout, paper, root, prepare]);

  useEffect(() => {
    if (drawing) void prepare().catch(error);
  }, [drawing, prepare, error]);

  const handlersRef = useLatestRef({
    hover(event: Event) {
      if (drag.current || mode === "once") return;
      const e = event as MouseEvent;
      const r = root.getBoundingClientRect();
      const scale = iframeScale(root);
      const p = paper && e.target && (e.target as Node).ownerDocument === paper
        ? { x: e.clientX * scale, y: e.clientY * scale }
        : { x: e.clientX - r.left, y: e.clientY - r.top };
      const hit = boxes.find(b => contains(b, p.x, p.y));
      const ids = [...new Set(boxes.filter(b => contains(b, p.x, p.y)).map(b => b.mark.id))];
      cards.hover(hit?.mark.id, hit?.fragment, ids);
    },
    context(event: Event) {
      if (!canEdit || drag.current) return;
      const e = event as MouseEvent;
      const r = root.getBoundingClientRect();
      const scale = iframeScale(root);
      const p = paper && e.target && (e.target as Node).ownerDocument === paper
        ? { x: e.clientX * scale, y: e.clientY * scale }
        : { x: e.clientX - r.left, y: e.clientY - r.top };
      const box = boxes.find(b => contains(b, p.x, p.y));
      if (!box) return;
      e.preventDefault(); e.stopPropagation();
      cards.context(box.mark, box.fragment, p.x + area.left, p.y + area.top);
    },
    down(event: Event) {
      const el = event.target as Element;
      if (el.closest('[data-testid="comment-menu"]')) return;
      const within = (node: Node) => root.contains(node) || plane.current?.contains(node) || button.current?.contains(node);
      active.current = !!(el.ownerDocument === paper || within(el));
      if (!plane.current?.contains(el)) close();
    },
    key(e: KeyboardEvent) {
      if (e.isComposing || e.target instanceof HTMLInputElement || !canEdit || !area.width || e.defaultPrevented) return;
      const el = e.target as Element | null;
      const input = el?.closest?.(editable);
      const within = (node: Node) => root.contains(node) || plane.current?.contains(node) || button.current?.contains(node);
      if (el && el.ownerDocument !== paper && !within(el) && !(el === document.body && active.current)) return;
      const own = el && plane.current?.contains(el);
      if (e.key === "Escape" && (own || drawing || open)) {
        e.preventDefault(); setHeld(false); drag.current = null; setDraft(undefined);
        setMode("off"); setRebind(undefined); close(); focus(); return;
      }
      if (undoKey(e)) {
        if (input && !(own && emptyComment(el))) return;
        if (!history.length && !pendingCreate.isWaiting()) return;
        e.preventDefault(); e.stopPropagation(); close(); focus();
        if (!pendingCreate.requestUndo()) void send("undo");
      } else if (e.key.toLowerCase() === "h" && !input && !e.metaKey && !e.ctrlKey && !e.altKey && !e.repeat) {
        e.preventDefault(); setHeld(true); close(); last.current = "";
      }
    },
    release(e: KeyboardEvent) {
      if (e.key.toLowerCase() !== "h" || !held) return;
      setHeld(false);
      if (!locked && last.current && !drag.current && !pendingCreate.isWaiting()) edit(last.current);
    },
    contextWhileDrawing(e: MouseEvent) {
      if (e.target === plane.current && drawing) handlersRef.current.context(e);
    },
    blur() {
      if (!paper || document.activeElement !== root) {
        setHeld(false); drag.current = null; setDraft(undefined);
      }
    },
  });

  useEffect(() => {
    const target = paper ?? root;
    const layer = plane.current;
    const onHover = (e: Event) => handlersRef.current.hover(e);
    const onContext = (e: Event) => handlersRef.current.context(e);
    const onDown = (e: Event) => handlersRef.current.down(e);
    const onKey = (e: KeyboardEvent) => handlersRef.current.key(e);
    const onRelease = (e: KeyboardEvent) => handlersRef.current.release(e);
    const onContextWhileDrawing = (e: MouseEvent) => handlersRef.current.contextWhileDrawing(e);
    const onBlur = () => handlersRef.current.blur();
    layer?.addEventListener("contextmenu", onContextWhileDrawing);
    target.addEventListener("pointermove", onHover);
    target.addEventListener("contextmenu", onContext, true);
    document.addEventListener("pointerdown", onDown, true);
    paper?.addEventListener("pointerdown", onDown, true);
    for (const doc of [document, paper]) {
      doc?.addEventListener("keydown", onKey, true);
      doc?.addEventListener("keyup", onRelease, true);
    }
    window.addEventListener("blur", onBlur);
    return () => {
      layer?.removeEventListener("contextmenu", onContextWhileDrawing);
      target.removeEventListener("pointermove", onHover);
      target.removeEventListener("contextmenu", onContext, true);
      document.removeEventListener("pointerdown", onDown, true);
      paper?.removeEventListener("pointerdown", onDown, true);
      for (const doc of [document, paper]) {
        doc?.removeEventListener("keydown", onKey, true);
        doc?.removeEventListener("keyup", onRelease, true);
      }
      window.removeEventListener("blur", onBlur);
    };
  }, [paper, root, handlersRef]);

  const point = (e: ReactPointer) => ({ x: e.clientX-area.left, y: e.clientY-area.top });
  const begin = (e: ReactPointer, box?: Fragment, edge?: Edge) => {
    if (e.button !== 0 || (!drawing && !edge) || !canEdit) return;
    e.stopPropagation(); e.preventDefault(); close(); stay(); focus();
    plane.current?.setPointerCapture(e.pointerId);
    drag.current = { start: point(e), box, edge, pointer: e.pointerId };
  };
  const outline = (e: ReactPointer, d: Drag) => dragBox(d.start, point(e), d.box, d.edge);
  const holding = useRef(false);
  holding.current = held;
  const finish = async (e: ReactPointer) => {
    const d = drag.current;
    if (!d || d.pointer !== e.pointerId) return;
    drag.current = null;
    const rect = outline(e, d);
    if (rect.width < 3 || rect.height < 3) { setDraft(undefined); return; }
    const lost = binding(projectId, name);
    if (mode === "once") setMode("off");
    setDraft(rect);
    const target = d.box ?? rebind ?? (lost && { mark: lost, fragment: 0 });
    setRebind(undefined);
    const id = pendingCreate.begin();
    try {
      const map = await prepare();
      if (!root.isConnected) return;
      const measured = surface.measure(map);
      const selection = capture(rect, measured);
      if (!selection.hits.length || (selection.side && occupied(surface, rect)))
        throw new Error(t("此处没有可定位的内容", "No source in this area"));
      const selected = new Set(selection.hits);
      const pages = new Set(measured.filter(h => selected.has(h.index)).map(h => h.page));
      const [page] = pages;
      let single = pages.size === 1 && !selection.side && !rebind;
      // A merged rectangle can cover several source anchors. Replace
      // those together while preserving fragments on other pages.
      if (d.box) {
        const { mark, fragments, hits } = d.box;
        const replaced = new Set(hits);
        const retained = fragments.flatMap(i => mark.ranges[i].hits ?? []).filter(i => !replaced.has(i));
        if (retained.length || fragments.length !== mark.ranges.length) single = false;
        if (!selection.side) selection.hits.push(...retained);
      }
      const reply = await send(target ? "resize" : "create", target?.mark, {
        ...selection, layout: map.key, fragment: target?.fragment ?? 0, fragments: d.box?.fragments ?? lost?.ranges.map((_, i) => i),
        placement: single ? placement(rect, page, surface.frame(page)) : undefined,
      });
      const outcome = await pendingCreate.settle(id, reply);
      if (outcome === "committed" && reply?.id) {
        last.current = reply.id;
        if (!holding.current && !drag.current && !target && active.current) {
          const markId = reply.id;
          afterSelection(() => edit(markId));
        }
      }
    } catch (e) { error(e); }
    finally {
      const latest = pendingCreate.isLatest(id);
      pendingCreate.finish(id);
      if (latest && !drag.current) setDraft(undefined);
    }
  };
  return <>
    {slot && createPortal(<>
      {canEdit && agents.length > 0 && <IconButton label={t("接收所有Agent改动", "Accept all Agent changes")}
        title={undefined} aria-describedby={tip+"-all"} data-testid="highlight-accept-all" onClick={() => { focus(); void send("acceptAll", undefined, {
          visible: Object.fromEntries(agents.map(m => [m.id, m.revision])),
        }); }}><CheckIcon /><Tooltip id={tip+"-all"} below>{t("接收所有Agent改动", "Accept all Agent changes")}</Tooltip></IconButton>}
      <IconButton ref={button} on={drawing} aria-pressed={drawing} disabled={!canEdit} data-testid="highlight-tool"
        data-locked={locked || undefined} className="relative"
        title={undefined} aria-describedby={tip} label={t("框选", "Highlight")}
        onClick={e => {
          toggleTool(e.detail === 2);
          last.current = "";
        }}>
        <HighlightIcon />{locked && <LockIcon size={10} className="absolute bottom-0 right-0 bg-surface" />}
        <Tooltip id={tip} below>{locked ? t("单击结束连续框选", "Click to stop highlighting") :
          t("框选 · 双击可连续框选。预览中按住 H 拖动，源码中选中文字后按 Ctrl+Alt+M。",
            "Highlight · Double-click to lock. Hold H and drag in the preview, or select source text and press Ctrl+Alt+M.")}</Tooltip>
      </IconButton>
    </>, slot)}
    {createPortal(<div ref={plane} className="nx-highlight-layer" tabIndex={-1} data-testid="highlight-layer"
      style={area} data-dark={dark || undefined} data-draw={drawing || undefined}
      onPointerDown={e => begin(e)}
      onPointerMove={e => {
        const d = drag.current;
        if (d) setDraft(outline(e, d));
        else if (locked || held) {
          const p = point(e), hit = boxes.find(b => contains(b, p.x, p.y));
          if (!(e.target as Element).closest(".nx-highlight-card")) cards.hover(hit?.mark.id, hit?.fragment);
        }
      }}
      onPointerUp={e => void finish(e)}
      onPointerCancel={() => { drag.current = null; setDraft(undefined); }}
      onWheel={e => {
        if (!(e.target as Element).closest(".nx-highlight-card")) (paper?.scrollingElement ?? root).scrollBy(e.deltaX, e.deltaY);
      }}>
      {boxes.map((box, i) => {
        const { left, top, width, height, mark } = box;
        return <div key={mark.id + "/" + i} data-testid="highlight-box" className="nx-highlight-box"
          style={{ left, top, width, height }} data-id={mark.id} data-purpose={mark.purpose} data-agent={mark.author === "agent" || undefined}
          data-active={open?.id === mark.id || undefined} data-arrive={last.current === mark.id || undefined}
          onPointerEnter={stay}
          onContextMenu={e => {
            if (!canEdit) return;
            e.preventDefault(); cards.context(mark, box.fragment, e.clientX, e.clientY);
          }}>
          {canEdit && !drawing && mark.author === "user" && !mark.suggestion && edges.map(edge =>
            <span key={edge} className="nx-highlight-handle" data-edge={edge} data-corner={edge.length === 2 || undefined}
              style={{ cursor: edge+"-resize" }} onPointerDown={e => begin(e, box, edge)} />)}
        </div>;
      })}
      {draft && <div className="nx-highlight-box" data-draft style={draft} />}
      {!draft && cards.card(current, area)}
      {detached.length > 0 && !drawing && <div className="absolute bottom-2 left-2 max-h-[40%] max-w-full overflow-auto pointer-events-auto bg-surface rounded-lg p-1">
        {detached.map(({ mark, fragment, r }) => <div key={mark.id + fragment} className="flex items-center">
          <Button disabled={!canEdit || mark.author !== "user" || !!mark.suggestion} title={mark.comment ?? r.file}
            onClick={() => { setRebind({ mark, fragment }); setMode("once"); }}>
            {t("重新定位", "Rebind")} · {r.file} {r.startLine}
          </Button>
          {canEdit && (mark.canDelete || mark.author === "agent") && <IconButton label={t("移除", "Remove")}
            onClick={e => mark.needsConfirmation && mark.author === "user"
              ? cards.context(mark, fragment, e.clientX, e.clientY)
              : (focus(), void send(mark.author === "user" ? "delete" : "accept", mark))}><CloseIcon /></IconButton>}
        </div>)}
      </div>}
      {failure && <div role="status" className="absolute left-2 bottom-2 t-meta bg-surface p-2 text-error">{failure}</div>}
    </div>, document.body)}
    {cards.actions}
  </>;
}
