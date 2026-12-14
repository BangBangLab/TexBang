import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { createPortal } from "react-dom";
import { EditorView } from "@codemirror/view";
import { useLatestRef } from "../hooks/useStableHooks";
import { documentOf } from "../panes/cite-match";
import { highlightCompartment } from "../panes/editor-setup";
import { commentGutter } from "../panes/comment-marks";
import { set, useStore } from "../store";
import { emptyComment, undoKey, useCards } from "./cards";
import { union, type Point, type Rect } from "./geometry";
import { usePendingCreate, useReview } from "./review";
import { selections, showHighlights, sourceField, sourceMarks } from "./source";
import { afterSelection, binding, setMode, useTool } from "./tool";
import "./highlights.css";

export type CommentsApi = { apply: () => void; start: () => boolean };
type Props = { handle: RefObject<CommentsApi | null>; editor: EditorView; projectId: string; path: string };

export default function SourceHighlights(props: Props) {
  const { path, projectId } = props;
  // A file outside the current build graph can still carry instructions.
  const name = useStore(s => /(?:\.(?:tex|ltx|inc)|^[^.]+)$/i.test(path) && s.owners[path]?.length
    ? documentOf(path, s.owners, s.previews, s.activePreview) : path);
  return <SourcePane key={JSON.stringify([projectId, name, path])} {...props} name={name} />;
}

function SourcePane({ editor, projectId, name, path, handle }: Props & { name: string }) {
  const review = useReview(projectId, name);
  const { highlights, canEdit, read, send, failure, history } = review;
  const mode = useTool();
  const drawing = canEdit && mode !== "off";
  const plane = useRef<HTMLDivElement>(null);
  const undoArmed = useRef(false);
  const focus = () => { editor.focus(); undoArmed.current = true; };
  const cards = useCards(review, plane, focus);
  const { open, close, edit } = cards;
  const requested = useStore(s => s.openThread);
  const [reinstall, reset] = useState(0);
  const drag = useRef<Point | null>(null);
  const pendingCreate = usePendingCreate(send);
  const hasMarks = useRef(false);
  hasMarks.current = highlights.length > 0;
  const [area, setArea] = useState<Rect>();
  const [box, setBox] = useState<Rect>();

  useLayoutEffect(() => {
    let timer = 0;
    const extension = [sourceField, commentGutter, EditorView.updateListener.of(update => {
      if (update.docChanged || update.selectionSet) undoArmed.current = false;
      if (!update.docChanged || !hasMarks.current) return;
      // Map decorations synchronously, then reconcile replacements and
      // reattached positions with the same anchors the Agent reads.
      window.clearTimeout(timer);
      timer = window.setTimeout(read, 350);
    })];
    editor.dispatch({ effects: highlightCompartment.reconfigure(extension) });
    return () => {
      window.clearTimeout(timer);
      if (highlightCompartment.get(editor.state) === extension)
        editor.dispatch({ effects: highlightCompartment.reconfigure([]) });
    };
  }, [editor, read, reinstall]);

  // CodeMirror replaces spans when their decorations change. Leave hover
  // to CSS so a pointer moving onto a mark can click the same span.
  const focusedId = open?.focus ? open.id : undefined;
  useLayoutEffect(() => {
    editor.dispatch({ effects: showHighlights.of(sourceMarks(editor.state.doc, path, highlights, focusedId)) });
  }, [editor, path, highlights, focusedId, reinstall]);

  useLayoutEffect(() => {
    if (!requested) return;
    const found = highlights.find(m => m.id === requested);
    const part = found?.ranges.findIndex(r => r.file === path && r.location === "exact") ?? -1;
    if (!found || part < 0) return;
    edit(found.id, part, true);
    set({ openThread: null });
  }, [requested, highlights, path]);

  useLayoutEffect(() => {
    editor.dom.toggleAttribute("data-highlight-brush", drawing);
    return () => editor.dom.removeAttribute("data-highlight-brush");
  }, [editor, drawing]);

  const mark = highlights.find(m => m.id === open?.id);
  const fragment = open?.fragment ?? 0;
  useLayoutEffect(() => {
    if (!mark && !failure) return;
    const place = () => {
      const frame = editor.scrollDOM.getBoundingClientRect();
      setArea({ left: frame.left, top: frame.top, width: frame.width, height: frame.height });
      const rects = Array.from(editor.contentDOM.querySelectorAll<HTMLElement>("[data-highlight]"))
        .filter(el => el.dataset.highlight === mark?.id && Number(el.dataset.fragment) === fragment)
        .flatMap(el => [...el.getClientRects()])
        .filter(r => r.bottom > frame.top && r.top < frame.bottom && r.right > frame.left && r.left < frame.right);
      // Syntax highlighting splits one selection into multiple DOM spans.
      // Place the card clear of the entire visible fragment, including math.
      let rect = rects.length ? rects.reduce<Rect>(union, rects[0]) : undefined;
      // Newlines have a source range and a gutter icon but no DOM glyph.
      // Use the mapped start of the decoration without expanding the range.
      if (!rect && mark) {
        const { from, to } = editor.viewport;
        editor.state.field(sourceField, false)?.between(from, to, (start, _end, value) => {
          const attr = value.spec.attributes;
          if (attr["data-highlight"] !== mark.id || Number(attr["data-fragment"]) !== fragment) return;
          const at = editor.coordsAtPos(start);
          if (at && at.bottom > frame.top && at.top < frame.bottom)
            rect = { left: at.left, top: at.top, width: 0, height: at.bottom-at.top };
          return false;
        });
      }
      setBox(rect && { ...rect, left: rect.left - frame.left, top: rect.top - frame.top });
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(editor.scrollDOM);
    editor.scrollDOM.addEventListener("scroll", place);
    return () => {
      observer.disconnect();
      editor.scrollDOM.removeEventListener("scroll", place);
    };
  }, [editor, mark, fragment, failure]);

  const handlersRef = useLatestRef({
    async create() {
      const state = editor.state;
      const parts = selections(state);
      if (!parts.length || !canEdit || !state.facet(EditorView.editable) || state.readOnly) return;
      const rebind = binding(projectId, name);
      if (mode === "once") setMode("off");
      close();
      const token = pendingCreate.begin();
      undoArmed.current = true;
      try {
        const reply = await send(rebind ? "relocate" : "source", rebind, { file: path, selections: parts });
        const outcome = await pendingCreate.settle(token, reply);
        if (outcome === "stale") {
          if (pendingCreate.isLatest(token)) undoArmed.current = false;
          return;
        }
        if (outcome !== "committed" || !reply?.id) {
          undoArmed.current = false;
          return;
        }
        if (state.doc !== editor.state.doc || !editor.state.selection.eq(state.selection) ||
            (!editor.hasFocus && !document.activeElement?.matches('[data-testid="highlight-tool"]'))) return;
        editor.dispatch({ selection: { anchor: state.selection.main.head } });
        undoArmed.current = true;
        const markId = reply.id;
        afterSelection(() => edit(markId));
      } finally {
        pendingCreate.finish(token);
      }
    },
    start() {
      if (!canEdit || !editor.state.selection.ranges.some(r => !r.empty)) return false;
      editor.focus();
      void handlersRef.current.create();
      return true;
    },
    down(event: MouseEvent) {
      const content = editor.contentDOM;
      const within = (t: EventTarget | null) => t instanceof Node && content.contains(t);
      const target = (e: MouseEvent) => (e.target as Element).closest<HTMLElement>("[data-highlight]");
      if (plane.current?.contains(event.target as Node) || (event.target as Element).closest('[data-testid="comment-menu"]')) return;
      // Keep the current mark intact through a click on its text.
      if (drawing || event.button !== 0 || !within(event.target) || !target(event)) close();
      undoArmed.current = false;
      drag.current = drawing && event.button === 0 && within(event.target)
        ? { x: event.clientX, y: event.clientY } : null;
      // Starting inside a previous selection normally moves that text.
      // Disarm native drag-and-drop before CodeMirror handles mousedown.
      const range = editor.state.selection.main;
      if (drag.current && !range.empty)
        editor.dispatch({ selection: { anchor: range.head } });
    },
    up(event: MouseEvent) {
      const start = drag.current;
      drag.current = null;
      // A click can collapse a previous selection. Only consume the brush
      // after CodeMirror has finished a new native selection.
      if (drawing && start && (start.x !== event.clientX || start.y !== event.clientY)) {
        void handlersRef.current.create();
      }
    },
    click(event: MouseEvent) {
      const content = editor.contentDOM;
      const within = (t: EventTarget | null) => t instanceof Node && content.contains(t);
      if (drawing || (!editor.state.selection.main.empty && within(event.target))) return;
      const el = (event.target as Element).closest<HTMLElement>("[data-highlight],[data-comments]");
      if (!el) return;
      const ids = el.dataset.comments?.split(" ") ?? [];
      for (let node: HTMLElement | null = el; node && node !== editor.dom; node = node.parentElement) {
        if (node.dataset.highlight) ids.push(node.dataset.highlight);
      }
      const uniqueIds = [...new Set(ids)];
      const found = highlights.find(m => m.id === uniqueIds[0]);
      if (!found) return;
      edit(found.id, Number(el.dataset.fragment ?? found.ranges.findIndex(r => r.file === path)), true, uniqueIds);
    },
    hover(event: PointerEvent) {
      if (event.buttons || mode === "once") return;
      const el = (event.target as Element).closest<HTMLElement>("[data-highlight],[data-comments]");
      const ids = el ? (() => {
        const list = el.dataset.comments?.split(" ") ?? [];
        for (let node: HTMLElement | null = el; node && node !== editor.dom; node = node.parentElement) {
          if (node.dataset.highlight) list.push(node.dataset.highlight);
        }
        return [...new Set(list)];
      })() : [];
      cards.hover(ids[0], Number(el?.dataset.fragment ?? 0), ids);
    },
    leave() {
      cards.hover();
    },
    context(event: MouseEvent) {
      const el = (event.target as Element).closest<HTMLElement>("[data-highlight]");
      const found = el && highlights.find(m => m.id === el.dataset.highlight);
      if (!el || !found || !canEdit) return;
      event.preventDefault();
      event.stopPropagation();
      cards.context(found, Number(el.dataset.fragment), event.clientX, event.clientY);
    },
    key(event: KeyboardEvent) {
      const content = editor.contentDOM;
      const within = (t: EventTarget | null) => t instanceof Node && content.contains(t);
      const el = event.target as Element;
      const own = plane.current?.contains(el);
      if (event.isComposing || el instanceof HTMLInputElement || event.defaultPrevented || (!own && !within(el))) return;
      if (event.key === "Escape" && (drawing || open)) {
        event.preventDefault();
        setMode("off"); cards.dismiss();
      } else if (canEdit && !own && (event.ctrlKey || event.metaKey) &&
          !event.shiftKey && event.altKey && event.key.toLowerCase() === "m" &&
          editor.state.selection.ranges.some(r => !r.empty)) {
        event.preventDefault(); event.stopPropagation();
        if (!event.repeat) void handlersRef.current.create();
      } else if (canEdit && undoKey(event) && (own ? emptyComment(el) || !(el instanceof HTMLTextAreaElement) : undoArmed.current)) {
        event.preventDefault(); event.stopPropagation();
        close(); editor.focus(); undoArmed.current = history.length > 1;
        if (!pendingCreate.requestUndo() && history.length) void send("undo");
      }
    },
  });

  useEffect(() => {
    const content = editor.contentDOM;
    handle.current = {
      apply: () => reset(n => n + 1),
      start: () => handlersRef.current.start(),
    };
    const onDown = (e: MouseEvent) => handlersRef.current.down(e);
    const onUp = (e: MouseEvent) => handlersRef.current.up(e);
    const onKey = (e: KeyboardEvent) => handlersRef.current.key(e);
    const onClick = (e: MouseEvent) => handlersRef.current.click(e);
    const onHover = (e: PointerEvent) => handlersRef.current.hover(e);
    const onLeave = () => handlersRef.current.leave();
    const onContext = (e: MouseEvent) => handlersRef.current.context(e);
    document.addEventListener("pointerdown", onDown, true);
    window.addEventListener("mouseup", onUp);
    document.addEventListener("keydown", onKey, true);
    editor.dom.addEventListener("click", onClick);
    editor.dom.addEventListener("pointermove", onHover);
    editor.dom.addEventListener("pointerleave", onLeave);
    content.addEventListener("contextmenu", onContext, true);
    return () => {
      document.removeEventListener("pointerdown", onDown, true);
      window.removeEventListener("mouseup", onUp);
      document.removeEventListener("keydown", onKey, true);
      handle.current = null;
      editor.dom.removeEventListener("click", onClick);
      editor.dom.removeEventListener("pointermove", onHover);
      editor.dom.removeEventListener("pointerleave", onLeave);
      content.removeEventListener("contextmenu", onContext, true);
    };
  }, [editor, handle, handlersRef]);

  return <>
    {area && createPortal(<div ref={plane} className="nx-highlight-layer" style={area}
      data-testid="source-highlight-layer">
      {box && mark && cards.card({ ...box, mark, fragment }, area)}
      {failure && <div role="status" className="absolute left-2 bottom-2 t-meta bg-surface p-2 text-error">{failure}</div>}
    </div>, document.body)}
    {cards.actions}
  </>;
}
