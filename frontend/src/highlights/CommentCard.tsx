import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Button, IconButton } from "../ui/Button";
import { TextArea } from "../ui/controls";
import { FloatingCard } from "../ui/FloatingCard";
import { CheckIcon, CloseIcon, MoreIcon } from "../ui/icons";
import { Menu, MenuItem } from "../ui/Menu";
import { toShell } from "../viewport";
import { usePick } from "../i18n";
import { Messages, Suggestion } from "../panes/CommentCards";
import Presets from "./Presets";
import { cardPosition, type Anchor, type Rect } from "./geometry";
import type { ReviewActions } from "./review";

type Props = {
  box: Anchor; area: Rect; focus: boolean; thread: boolean; canEdit: boolean;
  stay: () => void; leave: () => void; dismiss: () => void;
  send: ReviewActions["send"]; switchView: (thread: boolean) => void;
  cycle?: () => void; count: number;
};

export default function CommentCard({ box, area, focus, canEdit, thread, stay, leave, dismiss, send,
  switchView, cycle, count }: Props) {
  const t = usePick();
  const card = useRef<HTMLDivElement>(null);
  const dialog = useRef<HTMLDivElement>(null);
  const editor = useRef<HTMLTextAreaElement>(null);
  const more = useRef<HTMLButtonElement>(null);
  const { mark, fragment } = box;
  const range = mark.ranges[fragment], element = range.element;
  const [size, setSize] = useState({ width: 268, height: 152 });
  const [draft, setDraft] = useState(mark.comment ?? "");
  const [reply, setReply] = useState("");
  const [proposal, setProposal] = useState<string | null>(null);
  const [menu, setMenu] = useState<{ left: number; top: number } | null>(null);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const pending = useRef<(() => Promise<unknown>) | null>(null);
  const composing = useRef(false);
  const timer = useRef(0);
  const user = mark.author === "user";
  const canWrite = canEdit && user && mark.canInstruct;
  const editing = canWrite && !thread;
  const discussion = mark.purpose === "discussion";

  function flush() {
    window.clearTimeout(timer.current);
    const write = pending.current;
    pending.current = null;
    return write?.();
  }
  function change(text: string) {
    setDraft(text);
    window.clearTimeout(timer.current);
    pending.current = () => send("comment", mark, { comment: text });
    if (!composing.current) timer.current = window.setTimeout(flush, 350);
  }
  function insert(text: string) {
    const input = editor.current;
    if (!input) return;
    if (document.activeElement !== input && !input.dataset.touched)
      input.setSelectionRange(input.value.length, input.value.length);
    input.focus({ preventScroll: true });
    if (document.execCommand?.("insertText", false, text)) return;
    const room = input.maxLength - input.value.length + input.selectionEnd - input.selectionStart;
    input.setRangeText(text.slice(0, room), input.selectionStart, input.selectionEnd, "end");
    input.dataset.edited = "true";
    if (editing) change(input.value);
    else setReply(input.value);
  }
  async function act(op: string, fields = {}, finish = true) {
    if (busy) return;
    setBusy(true);
    try {
      const saved = flush();
      if (saved && !await saved) return;
      if (op && !await send(op, mark, fields)) return;
      if (op === "reply") setReply("");
      if (op === "return") switchView(false);
      else if (finish) dismiss();
    } finally { setBusy(false); }
  }
  const post = () => {
    if (editing) void act(proposal !== null && proposal !== mark.quote ? "suggest" : "", { suggestion: proposal });
    else if (reply.trim()) void act("reply", { comment: reply }, false);
  };
  useLayoutEffect(() => {
    if (focus) (editing ? editor : dialog).current?.focus({ preventScroll: true });
  }, [focus, editing, thread]);
  useLayoutEffect(() => {
    const observer = new ResizeObserver(() => {
      if (card.current) setSize({ width: card.current.offsetWidth, height: card.current.offsetHeight });
    });
    observer.observe(card.current!);
    return () => observer.disconnect();
  }, []);
  useEffect(() => () => { void flush(); }, []);
  useEffect(() => {
    if (!pending.current && document.activeElement !== editor.current) setDraft(mark.comment ?? "");
  }, [mark.comment]);
  const space = area.width - box.left - box.width - 12;
  const width = Math.min(space >= 216 ? space : 268, 268, Math.max(0, area.width - 8));
  const title = [element.label ?? element.name, element.row, element.column].filter(Boolean).join(" · ")
    || (element.type === "gap" ? t("间距", "Spacing") : range.file.split("/").pop() + " · " + range.startLine);
  const details = !editing || mark.messages.length > 1;
  const remove = () => { if (mark.needsConfirmation) setAsking(true); else void act("delete"); };
  return <FloatingCard ref={card} testid="highlight-card" className="nx-highlight-card p-2"
    style={{ width, ...cardPosition(box, size.width, size.height, area) }} onPointerEnter={stay} onPointerLeave={leave}
    onPointerDown={event => event.stopPropagation()}>
    <div ref={dialog} role="dialog" tabIndex={-1} className="flex min-w-0 flex-col gap-1"
      data-testid={editing ? "comment-composer" : "comment-thread"} data-thread={mark.id}
      aria-label={t(`关于「${mark.quote}」的批注串`, `Comment thread on ${mark.quote}`)}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing || e.target instanceof HTMLInputElement) return;
        if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); post(); }
      }}>
      <div className="flex items-center gap-1">
        <span className="t-meta min-w-0 flex-1 truncate text-ink-2" title={range.file + " · " + range.startLine}>
          {user ? discussion ? t("讨论", "Discussion") : t("待处理", "Pending") : t("已修改", "Modified")} · {title}
        </span>
        {cycle && <Button size="inline" onClick={cycle} data-testid="comment-cycle">
          {t(`切换 (${count})`, `Next (${count})`)}</Button>}
        {editing && <IconButton label={t("删除评论", "Delete comment")} data-testid="highlight-clear"
          onPointerDown={e => e.preventDefault()} onClick={() => void act("clear")}><CloseIcon /></IconButton>}
      </div>
      {mark.quote && <div className="nx-comment-quote t-meta">{mark.quote}</div>}
      {details && <Messages mark={mark} editing={editing} />}
      <Suggestion mark={mark} />
      {asking ? <div className="nx-comment-ask" data-testid="comment-delete-ask">
        <div className="t-meta">{t("为所有人删除这段对话？", "Delete this conversation for everyone?")}</div>
        <div className="nx-comment-foot">
          <Button size="inline" variant="danger" onClick={() => void act("delete", { confirmed: true })}
            data-testid="comment-delete-confirm">{t("删除", "Delete")}</Button>
          <Button size="inline" onClick={() => setAsking(false)}>{t("保留", "Keep")}</Button>
        </div>
      </div> : canEdit && user ? <>
        <TextArea key={editing ? "instruction" : "reply"} ref={editor} data-testid={editing ? "highlight-comment" : "reply-input"}
          className="nx-comment-field t-ui" rows={editing ? 2 : 1} maxLength={20000}
          value={editing ? draft : reply} aria-label={editing ? t("批注", "Comment") : t("回复", "Reply")}
          placeholder={editing ? t("添加评论…", "Add a comment…") : t("回复…", "Reply…")}
          onFocus={e => { e.currentTarget.dataset.touched = "true"; }}
          onCompositionStart={() => { composing.current = true; }}
          onCompositionEnd={e => { composing.current = false; if (editing) change(e.currentTarget.value); }}
          onChange={e => {
            e.currentTarget.dataset.edited = "true";
            if (editing) change(e.currentTarget.value);
            else setReply(e.currentTarget.value);
          }} onBlur={() => { void flush(); }} />
        <Presets insert={insert} />
        {editing && proposal !== null && <TextArea data-testid="comment-suggestion" className="nx-comment-field t-code-sm"
          aria-label={t("建议修改的文本", "Suggested text")} rows={2} maxLength={20000}
          value={proposal} onChange={e => setProposal(e.currentTarget.value)} />}
        <div className="nx-comment-foot">
          {editing ? <>
            {mark.canSuggest && <Button size="inline" data-testid="comment-suggest" aria-pressed={proposal !== null}
              onClick={() => setProposal(proposal === null ? mark.quote : null)}>{t("提出修改建议", "Suggest a change")}</Button>}
            <span className="flex-1" />
            <Button size="inline" data-testid="comment-post" disabled={busy || (proposal !== null && !proposal.trim())}
              onClick={post}>{t("完成", "Done")}</Button>
          </> : <>
            {reply.trim() ? <Button size="inline" onClick={post} disabled={busy} data-testid="comment-reply">
              {t("回复", "Reply")}</Button> : mark.suggestion ?
              <Button size="inline" onClick={() => void act("takeSuggestion")} data-testid="comment-accept">
                {t("采纳", "Accept")}</Button> :
              <Button size="inline" onClick={() => void act("resolve")} data-testid="comment-resolve">
                {t("解决", "Resolve")}</Button>}
            <span className="flex-1" />
          </>}
          <IconButton ref={more} label={t("更多", "More")} data-testid="comment-more" onClick={() => {
            const rect = more.current!.getBoundingClientRect();
            setMenu(menu ? null : { left: toShell(rect.left), top: toShell(rect.bottom + 4) });
          }}><MoreIcon size={14} /></IconButton>
        </div>
      </> : canEdit && !user ? <div className="nx-comment-foot">
        <Button size="inline" onClick={() => void act("return")}>{t("添加评论", "Add comment")}</Button>
        <Button size="inline" onClick={() => void act("accept")}>{t("标记为完成", "Mark complete")}</Button>
      </div> : null}
    </div>
    {menu && createPortal(<Menu open wanted={menu} anchor={more} testid="comment-menu" onClose={() => setMenu(null)}>
      {mark.canRevise && <MenuItem role="menuitemcheckbox" aria-checked={discussion}
        icon={discussion ? <CheckIcon /> : undefined} onClick={() => {
          setMenu(null); void act("purpose", { purpose: discussion ? "revision" : "discussion" }, false);
          more.current?.focus();
        }}>{t("仅用于讨论", "Discussion only")}</MenuItem>}
      {canWrite && <MenuItem onClick={() => { setMenu(null); switchView(editing); }}>
        {editing ? t("查看并回复", "View and reply") : t("编辑批注", "Edit comment")}</MenuItem>}
      {!mark.suggestion && editing && <MenuItem onClick={() => { setMenu(null); void act("resolve"); }}>
        {t("解决", "Resolve")}</MenuItem>}
      {mark.canDelete && <MenuItem danger onClick={() => { setMenu(null); remove(); }}>
        {t("删除此批注串", "Delete this thread")}</MenuItem>}
    </Menu>, document.body)}
  </FloatingCard>;
}
