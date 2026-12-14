import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { EditorView } from "@codemirror/view";
import { documentOf } from "../panes/cite-match";
import { highlightCompartment } from "../panes/editor-setup";
import { useStore } from "../store";
import { emptyComment, undoKey, useCards } from "./cards";
import type { Point, Rect } from "./geometry";
import { useReview } from "./review";
import { selections, showHighlights, sourceField, sourceMarks } from "./source";
import { afterSelection, setMode, useTool } from "./tool";
import "./highlights.css";

type Props = { editor: EditorView; projectId: string; path: string };

export default function SourceHighlights(props: Props) {
  const { path, projectId } = props;
  // A file outside the current build graph can still carry instructions.
  const name = useStore(s => s.owners[path]?.length
    ? documentOf(path, s.owners, s.previews, s.activePreview) : path);
  return <SourcePane key={JSON.stringify([projectId, name, path])} {...props} name={name} />;
}

function SourcePane({ editor, projectId, name, path }: Props & { name: string }) {
  const review = useReview(projectId, name);
  const { highlights, canEdit, read, send, failure, history } = review;
  const mode = useTool();
  const drawing = canEdit && mode !== "off";
  const plane = useRef<HTMLDivElement>(null);
  const undoArmed = useRef(false);
  const focus = () => { editor.focus(); undoArmed.current = true; };
  const cards = useCards(review, plane, focus);
  const { open, close, edit } = cards;
  const pointer = useRef<Point | null>(null);
  const drag = useRef<Point | null>(null);
  const pending = useRef<{ undo: boolean } | null>(null);
  const hasMarks = useRef(false);
  hasMarks.current = highlights.length > 0;
  const [area, setArea] = useState<Rect>();
  const [box, setBox] = useState<Rect>();

  useLayoutEffect(() => {
    let timer = 0;
    const extension = [sourceField, EditorView.updateListener.of(update => {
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
  }, [editor, read]);

  useLayoutEffect(() => {
    editor.dispatch({ effects: showHighlights.of(sourceMarks(editor.state.doc, path, highlights)) });
  }, [editor, path, highlights]);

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
      const p = pointer.current;
      const r = p && rects.find(r => p.y >= r.top && p.y <= r.bottom && p.x >= r.left && p.x <= r.right)
        || rects.at(-1);
      setBox(r && { left: r.left-frame.left, top: r.top-frame.top, width: r.width, height: r.height });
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

  useEffect(() => {
    const content = editor.contentDOM;
    const within = (target: EventTarget | null) => target instanceof Node && content.contains(target);
    const target = (event: MouseEvent) => (event.target as Element).closest<HTMLElement>("[data-highlight]");
    const create = async () => {
      const state = editor.state;
      const parts = selections(state);
      if (!parts.length || !canEdit || !state.facet(EditorView.editable) || state.readOnly) return;
      if (mode === "once") setMode("off");
      close();
      pointer.current = null;
      const gesture = { undo: false };
      pending.current = gesture;
      undoArmed.current = true;
      const reply = await send("source", undefined, { file: path, selections: parts });
      if (pending.current !== gesture) return;
      pending.current = null;
      if (!reply?.id || gesture.undo) {
        undoArmed.current = false;
        if (reply?.undo && gesture.undo) void send("undo");
        return;
      }
      if (state.doc !== editor.state.doc || !editor.state.selection.eq(state.selection) ||
          (!editor.hasFocus && !document.activeElement?.matches('[data-testid="highlight-tool"]'))) return;
      editor.dispatch({ selection: { anchor: state.selection.main.head } });
      undoArmed.current = true;
      const markId = reply.id;
      afterSelection(() => edit(markId));
    };
    const down = (event: MouseEvent) => {
      if (plane.current?.contains(event.target as Node)) return;
      close();
      undoArmed.current = false;
      drag.current = drawing && event.button === 0 && within(event.target)
        ? { x: event.clientX, y: event.clientY } : null;
      // Starting inside a previous selection normally moves that text.
      // Disarm native drag-and-drop before CodeMirror handles mousedown.
      const range = editor.state.selection.main;
      if (drag.current && !range.empty)
        editor.dispatch({ selection: { anchor: range.head } });
    };
    const up = (event: MouseEvent) => {
      const start = drag.current;
      drag.current = null;
      // A click can collapse a previous selection. Only consume the brush
      // after CodeMirror has finished a new native selection.
      if (drawing && start && (start.x !== event.clientX || start.y !== event.clientY)) void create();
    };
    const hover = (event: PointerEvent) => {
      if (event.buttons || mode === "once") return;
      const el = target(event);
      pointer.current = { x: event.clientX, y: event.clientY };
      cards.hover(el?.dataset.highlight, Number(el?.dataset.fragment));
    };
    const leave = () => cards.hover();
    const context = (event: MouseEvent) => {
      const el = target(event);
      const found = el && highlights.find(m => m.id === el.dataset.highlight);
      if (!el || !found || !canEdit) return;
      event.preventDefault();
      event.stopPropagation();
      cards.context(found, Number(el.dataset.fragment), event.clientX, event.clientY);
    };
    const key = (event: KeyboardEvent) => {
      const el = event.target as Element;
      const own = plane.current?.contains(el);
      if (event.isComposing || el instanceof HTMLInputElement || event.defaultPrevented || (!own && !within(el))) return;
      if (event.key === "Escape" && (drawing || open)) {
        event.preventDefault();
        close(); setMode("off"); editor.focus();
      } else if (canEdit && !own && (event.ctrlKey || event.metaKey) &&
          !event.shiftKey && !event.altKey && event.key.toLowerCase() === "h" &&
          editor.state.selection.ranges.some(r => !r.empty)) {
        event.preventDefault(); event.stopPropagation();
        if (!event.repeat) void create();
      } else if (canEdit && undoKey(event) && (own ? emptyComment(el) : undoArmed.current)) {
        event.preventDefault(); event.stopPropagation();
        close(); editor.focus(); undoArmed.current = false;
        if (pending.current) pending.current.undo = true;
        else if (history.length) void send("undo");
      }
    };
    document.addEventListener("pointerdown", down, true);
    window.addEventListener("mouseup", up);
    document.addEventListener("keydown", key, true);
    content.addEventListener("pointermove", hover);
    content.addEventListener("pointerleave", leave);
    content.addEventListener("contextmenu", context, true);
    return () => {
      document.removeEventListener("pointerdown", down, true);
      window.removeEventListener("mouseup", up);
      document.removeEventListener("keydown", key, true);
      content.removeEventListener("pointermove", hover);
      content.removeEventListener("pointerleave", leave);
      content.removeEventListener("contextmenu", context, true);
    };
  });

  return <>
    {area && createPortal(<div ref={plane} className="nx-highlight-layer" style={area}
      data-testid="source-highlight-layer">
      {box && mark && cards.card({ ...box, mark, fragment }, area)}
      {failure && <div role="status" className="absolute left-2 bottom-2 t-meta bg-surface p-2 text-error">{failure}</div>}
    </div>, document.body)}
    {cards.actions}
  </>;
}
