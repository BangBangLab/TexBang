import { useEffect, useLayoutEffect, useMemo, useRef, useState, type PointerEvent as ReactPointer } from "react";
import { createPortal } from "react-dom";
import { IconButton, Button } from "../ui/Button";
import { CheckIcon, CloseIcon, HighlightIcon, LockIcon } from "../ui/icons";
import { Menu, MenuItem } from "../ui/Menu";
import { usePick } from "../i18n";
import { toShell } from "../viewport";
import { htmlSurface, occupied, pdfSurface, placement, restore, type Surface } from "./adapters";
import { capture, contains, dragBox, edges, project, type Edge, type Fragment, type Mark, type Point, type Rect } from "./geometry";
import CommentCard from "./CommentCard";
import { useReview } from "./review";
import "./highlights.css";

type Props = { projectId: string; name: string; dark: boolean };
type Drag = { start: Point; edge?: Edge; box?: Fragment; pointer: number };
type Open = { id: string; fragment: number; focus: boolean };
const editable = "textarea, input, select, [contenteditable=true], [role=textbox], .xterm";

export default function HighlightLayer({ root, paper, version, ...props }: Props & {
  root?: HTMLElement | null; paper?: Document; version: string;
}) {
  const surface = useMemo(() => paper ? htmlSurface(paper, version) : root ? pdfSurface(root, version) : null,
    [root, paper, version]);
  return surface?.version ? <Reader key={props.projectId + props.name + surface.version} surface={surface} {...props} /> : null;
}

function Reader({ projectId, name, dark, surface }: Props & { surface: Surface }) {
  const t = usePick();
  const { root, paper } = surface;
  const { highlights, canEdit, prepare, layout, send, failure, error, history } = useReview(projectId, name, surface);
  const [mode, setMode] = useState<"off" | "once" | "locked">("off");
  const [held, setHeld] = useState(false);
  const drawing = canEdit && (held || mode !== "off");
  const [open, setOpen] = useState<Open>();
  const [menu, setMenu] = useState<{ mark: Mark; left: number; top: number }>();
  const [draft, setDraft] = useState<Rect>();
  const [rebind, setRebind] = useState<{mark: Mark; fragment: number}>();
  const drag = useRef<Drag | null>(null);
  const plane = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const last = useRef("");
  const waiting = useRef(0);
  const newest = useRef(0);
  const pendingUndo = useRef(false);
  const hide = useRef(0);
  const active = useRef(false);
  const [tick, update] = useState(0);
  const [slot, setSlot] = useState<Element | null>(null);
  const [area, setArea] = useState<Rect>({ left: 0, top: 0, width: 0, height: 0 });
  const locked = mode === "locked";
  const agents = highlights.filter(m => m.author === "agent");
  const detached = highlights.flatMap(mark => mark.ranges.map((r, fragment) => ({ mark, fragment, r })))
    .filter(({ r }) => r.location === "detached" || (layout && !r.hits?.length));
  const marked = useMemo(() => new Set(highlights.flatMap(mark => mark.ranges.flatMap(r => r.hits ?? []))),
    [highlights]);
  const boxes = useMemo(() => layout && marked.size ? project(highlights, surface.measure(layout, marked),
    p => restore(p, surface.frame(p.page))) : [],
    [highlights, marked, surface, layout, tick]);
  const current = open && (boxes.find(b => b.mark.id === open.id && b.fragment === open.fragment) ??
    boxes.find(b => b.mark.id === open.id));
  const stay = () => { window.clearTimeout(hide.current); hide.current = 0; };
  const leave = () => {
    stay();
    hide.current = window.setTimeout(() => {
      if (!plane.current?.contains(document.activeElement) || document.activeElement === plane.current) setOpen(undefined);
    }, 240);
  };
  const edit = (id: string) => { stay(); setOpen({ id, fragment: 0, focus: true }); };
  const focus = () => { active.current = true; plane.current?.focus({ preventScroll: true }); };

  useLayoutEffect(() => {
    let raf = 0;
    const measure = () => {
      raf = 0;
      const r = root.getBoundingClientRect();
      setArea({ left: r.left, top: r.top, width: r.width, height: r.height });
      setSlot(document.querySelector("[data-highlight-slot]"));
      update(n => n+1);
    };
    measure();
    const schedule = () => { if (!raf) raf = requestAnimationFrame(measure); };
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
      observer.disconnect(); mutation.disconnect(); cancelAnimationFrame(raf); stay();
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

  useEffect(() => {
    const target = paper ?? root;
    const within = (node: Node) => root.contains(node) || plane.current?.contains(node) || button.current?.contains(node);
    const position = (e: MouseEvent) => {
      const r = root.getBoundingClientRect();
      const scale = r.width / (root.clientWidth || 1);
      return paper && e.target && (e.target as Node).ownerDocument === paper
        ? { x: e.clientX*scale, y: e.clientY*scale } : { x: e.clientX-r.left, y: e.clientY-r.top };
    };
    const under = (e: MouseEvent) => {
      const { x, y } = position(e);
      return boxes.find(b => contains(b, x, y));
    };
    const hover = (event: Event) => {
      if (drag.current || menu || mode === "once" || plane.current?.querySelector("textarea:focus")) return;
      const hit = under(event as MouseEvent);
      if (hit) {
        stay();
        if (hit.mark.id !== open?.id || hit.fragment !== open.fragment)
          setOpen({ id: hit.mark.id, fragment: hit.fragment, focus: false });
      } else if (open && !hide.current) leave();
    };
    const context = (event: Event) => {
      if (!canEdit || drag.current) return;
      const e = event as MouseEvent, box = under(e);
      if (!box) return;
      e.preventDefault(); e.stopPropagation();
      const { x, y } = position(e);
      setMenu({ mark: box.mark, left: toShell(x+area.left), top: toShell(y+area.top) });
      setOpen(undefined);
    };
    const down = (event: Event) => {
      const el = event.target as Element;
      active.current = !!(el.ownerDocument === paper || within(el));
      if (!plane.current?.contains(el)) setOpen(undefined);
    };
    const stop = () => { setHeld(false); drag.current = null; setDraft(undefined); };
    const key = (e: KeyboardEvent) => {
      if (e.isComposing || !canEdit || !area.width || e.defaultPrevented) return;
      const el = e.target as Element | null;
      const input = el?.closest?.(editable);
      if (el && el.ownerDocument !== paper && !within(el) && !(el === document.body && active.current)) return;
      const own = el && plane.current?.contains(el);
      if (e.key === "Escape" && (own || drawing || open)) {
        e.preventDefault(); stop(); setMode("off"); setRebind(undefined); setOpen(undefined); focus(); return;
      }
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "z") {
        if (input && !(own && el instanceof HTMLTextAreaElement && !el.value && !el.dataset.edited)) return;
        if (!history.length && !waiting.current) return;
        e.preventDefault(); e.stopPropagation(); setOpen(undefined); focus();
        if (waiting.current) pendingUndo.current = true;
        else void send("undo");
      } else if (e.key.toLowerCase() === "h" && !input && !e.metaKey && !e.ctrlKey && !e.altKey && !e.repeat) {
        e.preventDefault(); setHeld(true); setOpen(undefined); last.current = "";
      }
    };
    const release = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() !== "h" || !held) return;
      setHeld(false);
      if (!locked && last.current && !drag.current && !waiting.current) edit(last.current);
    };
    const layer = plane.current;
    const contextWhileDrawing = (e: MouseEvent) => {
      if (e.target === layer && drawing) context(e);
    };
    layer?.addEventListener("contextmenu", contextWhileDrawing);
    target.addEventListener("pointermove", hover);
    target.addEventListener("contextmenu", context, true);
    document.addEventListener("pointerdown", down, true);
    paper?.addEventListener("pointerdown", down, true);
    for (const doc of [document, paper]) {
      doc?.addEventListener("keydown", key, true);
      doc?.addEventListener("keyup", release, true);
    }
    const blur = () => { if (!paper || document.activeElement !== root) stop(); };
    window.addEventListener("blur", blur);
    return () => {
      layer?.removeEventListener("contextmenu", contextWhileDrawing);
      target.removeEventListener("pointermove", hover);
      target.removeEventListener("contextmenu", context, true);
      document.removeEventListener("pointerdown", down, true);
      paper?.removeEventListener("pointerdown", down, true);
      for (const doc of [document, paper]) {
        doc?.removeEventListener("keydown", key, true);
        doc?.removeEventListener("keyup", release, true);
      }
      window.removeEventListener("blur", blur);
    };
  });

  const point = (e: ReactPointer) => ({ x: e.clientX-area.left, y: e.clientY-area.top });
  const begin = (e: ReactPointer, box?: Fragment, edge?: Edge) => {
    if (e.button !== 0 || (!drawing && !edge) || !canEdit) return;
    e.stopPropagation(); e.preventDefault(); setOpen(undefined); stay(); focus();
    plane.current?.setPointerCapture(e.pointerId);
    drag.current = { start: point(e), box, edge, pointer: e.pointerId };
  };
  const outline = (e: ReactPointer, d: Drag) => dragBox(d.start, point(e), d.box, d.edge);
  const continuing = useRef(false);
  continuing.current = held || locked;
  const finish = async (e: ReactPointer) => {
    const d = drag.current;
    if (!d || d.pointer !== e.pointerId) return;
    drag.current = null;
    const rect = outline(e, d);
    if (rect.width < 3 || rect.height < 3) { setDraft(undefined); return; }
    if (mode === "once") setMode("off");
    setDraft(rect);
    const target = d.box ?? rebind;
    setRebind(undefined);
    waiting.current++;
    const id = ++newest.current;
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
        ...selection, layout: map.key, fragment: target?.fragment ?? 0, fragments: d.box?.fragments,
        placement: single ? placement(rect, page, surface.frame(page)) : undefined,
      });
      if (reply?.id && id === newest.current) {
        last.current = reply.id;
        if (pendingUndo.current) {
          pendingUndo.current = false;
          await send("undo");
        } else if (!continuing.current && !drag.current && !target && active.current) edit(reply.id);
      }
    } catch (e) { error(e); }
    finally {
      waiting.current--;
      if (id === newest.current) {
        pendingUndo.current = false;
        if (!drag.current) setDraft(undefined);
      }
    }
  };
  return <>
    {slot && createPortal(<>
      {canEdit && agents.length > 0 && <IconButton label={t("接收所有Agent改动", "Accept all Agent changes")}
        data-testid="highlight-accept-all" onClick={() => void send("acceptAll", undefined, {
          visible: Object.fromEntries(agents.map(m => [m.id, m.revision])),
        })}><CheckIcon /></IconButton>}
      <IconButton ref={button} on={drawing} aria-pressed={drawing} disabled={!canEdit} data-testid="highlight-tool"
        data-locked={locked || undefined} className="relative"
        label={t("框选 (H) · 双击连续框选", "Highlight (H) · Double-click to lock")}
        onClick={e => {
          if (e.detail === 2) { setMode("locked"); return; }
          setMode(mode === "off" ? "once" : "off");
          if (locked && last.current && !waiting.current) edit(last.current);
          if (mode !== "off") setRebind(undefined);
          last.current = "";
        }}><HighlightIcon />{locked && <LockIcon size={10} className="absolute bottom-0 right-0 bg-surface" />}</IconButton>
    </>, slot)}
    {createPortal(<div ref={plane} className="nx-highlight-layer" tabIndex={-1} data-testid="highlight-layer"
      style={area} data-dark={dark || undefined} data-draw={drawing || undefined}
      onPointerDown={e => begin(e)}
      onPointerMove={e => {
        const d = drag.current;
        if (d) setDraft(outline(e, d));
        else if (locked || held) {
          const p = point(e), hit = boxes.find(b => contains(b, p.x, p.y));
          if (hit) { stay(); setOpen({ id: hit.mark.id, fragment: hit.fragment, focus: false }); }
          else if (!(e.target as Element).closest(".nx-highlight-card")) leave();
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
          style={{ left, top, width, height }} data-id={mark.id} data-agent={mark.author === "agent" || undefined}
          data-active={open?.id === mark.id || undefined} data-arrive={last.current === mark.id || undefined}
          onPointerEnter={stay}
          onContextMenu={e => {
            if (!canEdit) return;
            e.preventDefault(); setOpen(undefined); setMenu({ mark, left: toShell(e.clientX), top: toShell(e.clientY) });
          }}>
          {canEdit && !drawing && mark.author === "user" && edges.map(edge =>
            <span key={edge} className="nx-highlight-handle" data-edge={edge} data-corner={edge.length === 2 || undefined}
              style={{ cursor: edge+"-resize" }} onPointerDown={e => begin(e, box, edge)} />)}
        </div>;
      })}
      {draft && <div className="nx-highlight-box" data-draft style={draft} />}
      {current && open && !draft && !menu && <CommentCard key={current.mark.id} box={current}
        area={area} focus={open.focus} canEdit={canEdit} stay={stay} leave={leave}
        onSave={comment => void send("comment", current.mark, { comment })}
        onClear={() => { setOpen(undefined); focus(); void send("clear", current.mark); }} />}
      {detached.length > 0 && !drawing && <div className="absolute bottom-2 left-2 max-h-[40%] max-w-full overflow-auto pointer-events-auto bg-surface rounded-lg p-1">
        {detached.map(({ mark, fragment, r }) => <div key={mark.id + fragment} className="flex items-center">
          <Button disabled={!canEdit || mark.author !== "user"} title={mark.comment ?? r.file}
            onClick={() => { setRebind({ mark, fragment }); setMode("once"); }}>
            {t("重新定位", "Rebind")} · {r.file} {r.startLine}
          </Button>
          {canEdit && <IconButton label={t("移除", "Remove")} onClick={() => void send(mark.author === "user" ? "delete" : "accept", mark)}><CloseIcon /></IconButton>}
        </div>)}
      </div>}
      {failure && <div role="status" className="absolute left-2 bottom-2 t-meta bg-surface p-2 text-error">{failure}</div>}
    </div>, document.body)}
    <Menu open={!!menu} onClose={() => setMenu(undefined)} wanted={menu ?? null} testid="highlight-menu">
      {menu?.mark.author === "agent" ? <>
        <MenuItem onClick={() => { void send("accept", menu.mark); setMenu(undefined); focus(); }}>
          {t("标记为完成", "Mark complete")}</MenuItem>
        <MenuItem onClick={async () => {
          setMenu(undefined);
          const result = await send("return", menu.mark);
          if (result?.id) edit(result.id);
        }}>{t("添加评论", "Add comment")}</MenuItem>
      </> : menu && <MenuItem onClick={() => {
        void send("delete", menu.mark); setMenu(undefined); focus();
      }}>{t("删除框选", "Delete highlight")}</MenuItem>}
    </Menu>
  </>;
}
