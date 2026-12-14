import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { IconButton } from "../ui/Button";
import { TextArea } from "../ui/controls";
import { FloatingCard } from "../ui/FloatingCard";
import { CloseIcon } from "../ui/icons";
import { usePick } from "../i18n";
import Presets from "./Presets";
import { cardPosition, type Anchor, type Rect } from "./geometry";

export default function CommentCard({ box, area, focus, canEdit, onSave, onClear, stay, leave }: {
  box: Anchor; area: Rect; focus: boolean; canEdit: boolean;
  onSave: (body: string) => void; onClear: () => void; stay: () => void; leave: () => void;
}) {
  const t = usePick();
  const card = useRef<HTMLDivElement>(null);
  const editor = useRef<HTMLTextAreaElement>(null);
  const { mark, fragment } = box;
  const range = mark.ranges[fragment], element = range.element;
  const [size, setSize] = useState({ width: 244, height: 112 });
  const [draft, setDraft] = useState(mark.comment ?? "");
  const pending = useRef<(() => void) | null>(null);
  const composing = useRef(false);
  const timer = useRef(0);
  function flush() {
    window.clearTimeout(timer.current);
    pending.current?.();
    pending.current = null;
  }
  function change(text: string) {
    setDraft(text);
    window.clearTimeout(timer.current);
    pending.current = () => onSave(text);
    if (!composing.current) timer.current = window.setTimeout(flush, 350);
  }
  function insert(text: string) {
    const input = editor.current;
    if (!input) return;
    if (document.activeElement !== input && !input.dataset.touched)
      input.setSelectionRange(input.value.length, input.value.length);
    input.focus({ preventScroll: true });
    // Use the browser's editing transaction so Ctrl+Z undoes the insertion.
    if (document.execCommand?.("insertText", false, text)) return;
    const room = input.maxLength - input.value.length + input.selectionEnd - input.selectionStart;
    input.setRangeText(text.slice(0, room), input.selectionStart, input.selectionEnd, "end");
    input.dataset.edited = "true";
    change(input.value);
  }
  useLayoutEffect(() => {
    if (focus) editor.current?.focus({ preventScroll: true });
  }, [focus]);
  useLayoutEffect(() => {
    const observer = new ResizeObserver(() => {
      if (card.current) setSize({ width: card.current.offsetWidth, height: card.current.offsetHeight });
    });
    observer.observe(card.current!);
    return () => observer.disconnect();
  }, []);
  useEffect(() => () => flush(), []);
  useEffect(() => {
    if (!pending.current && document.activeElement !== editor.current) setDraft(mark.comment ?? "");
  }, [mark.comment]);
  const space = area.width - box.left - box.width - 12;
  const width = Math.min(space >= 180 ? space : 244, 244, Math.max(0, area.width - 8));
  const title = [element.label ?? element.name, element.row, element.column].filter(Boolean).join(" · ")
    || (element.type === "gap" ? t("间距", "Spacing") : range.file.split("/").pop() + " · " + range.startLine);
  return <FloatingCard ref={card} testid="highlight-card" className="nx-highlight-card p-2"
    style={{ width, ...cardPosition(box, size.width, size.height, area) }} onPointerEnter={stay} onPointerLeave={leave}
    onPointerDown={event => event.stopPropagation()}>
    <div className="flex items-center gap-1">
      <span className="t-meta min-w-0 flex-1 truncate text-ink-2" title={range.file + " · " + range.startLine}>
        {mark.author === "agent" ? "Agent · " : ""}{title}{mark.ranges.length > 1 ? " (" + mark.ranges.length + ")" : ""}
      </span>
      {canEdit && mark.author === "user" && <IconButton label={t("删除评论", "Delete comment")} data-testid="highlight-clear"
        onPointerDown={e => e.preventDefault()} onClick={() => {
          flush(); setDraft(""); onClear();
        }}><CloseIcon /></IconButton>}
    </div>
    {canEdit && mark.author === "user" ? <><TextArea ref={editor} data-testid="highlight-comment"
      className="t-ui w-full resize-y bg-transparent p-1 text-ink" rows={3} maxLength={20000}
      value={draft} aria-label={t("框选评论", "Highlight comment")} placeholder={t("添加评论…", "Add a comment…")}
      onFocus={e => { e.currentTarget.dataset.touched = "true"; }}
      onCompositionStart={() => { composing.current = true; }}
      onCompositionEnd={e => { composing.current = false; change(e.currentTarget.value); }}
      onChange={e => { e.currentTarget.dataset.edited = "true"; change(e.currentTarget.value); }} onBlur={flush} />
      <Presets insert={insert} /></>
      : <div className="t-ui whitespace-pre-wrap break-words p-1">{mark.comment ||
        (mark.author === "agent" ? t("已修改，右键审阅", "Modified. Right-click to review.") : t("暂无评论", "No comment"))}</div>}
  </FloatingCard>;
}
