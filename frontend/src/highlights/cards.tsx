import { useEffect, useRef, useState, type RefObject } from "react";
import { usePick } from "../i18n";
import { Menu, MenuItem } from "../ui/Menu";
import { toShell } from "../viewport";
import { returnToOpener } from "../panes/CommentCards";
import CommentCard from "./CommentCard";
import type { Anchor, Mark, Rect } from "./geometry";
import type { ReviewActions } from "./review";

type Open = { id: string; fragment: number; focus: boolean; thread: boolean; ids: string[] };

/** Pane adapters supply rectangles and focus. All other actions share one
 * lifecycle, including overlap navigation and the Agent return gesture. */
export function useCards(
  { canEdit, send, highlights }: ReviewActions, plane: RefObject<HTMLDivElement | null>, focus: () => void,
) {
  const t = usePick();
  const [open, setOpen] = useState<Open>();
  const [menu, setMenu] = useState<{ mark: Mark; fragment: number; left: number; top: number; confirm?: boolean }>();
  const hide = useRef(0);
  const stay = () => { window.clearTimeout(hide.current); hide.current = 0; };
  useEffect(() => () => window.clearTimeout(hide.current), []);
  const close = () => { stay(); setOpen(undefined); };
  const dismiss = () => { close(); focus(); returnToOpener(); };
  const leave = () => {
    if (hide.current) return;
    hide.current = window.setTimeout(() => {
      hide.current = 0;
      if (!plane.current?.querySelector(":focus") && !document.querySelector('[data-testid="comment-menu"]'))
        setOpen(undefined);
    }, 260);
  };
  const edit = (id: string, fragment = 0, thread = false, ids = [id]) => {
    stay(); setOpen({ id, fragment, focus: true, thread, ids });
  };
  const hover = (id?: string, fragment = 0, ids = id ? [id] : []) => {
    if (menu || document.querySelector('.nx-highlight-card:focus-within,[data-testid="comment-menu"]')) return;
    if (!id) { if (open) leave(); return; }
    stay();
    if (id !== open?.id || fragment !== open.fragment) setOpen({ id, fragment, focus: false, thread: false, ids });
  };
  const context = (mark: Mark, fragment: number, x: number, y: number) => {
    close();
    setMenu({ mark, fragment, left: toShell(x), top: toShell(y) });
  };
  const card = (box: Anchor | undefined, area: Rect) => {
    if (!box || !open || menu) return null;
    const choices = open.ids.filter(id => highlights.some(m => m.id === id));
    const cycle = () => {
      const id = choices[(choices.indexOf(open.id)+1) % choices.length];
      const mark = highlights.find(m => m.id === id)!;
      const file = box.mark.ranges[box.fragment].file;
      edit(id, Math.max(0, mark.ranges.findIndex(r => r.file === file)), true, choices);
    };
    return <CommentCard key={box.mark.id} box={box} area={area} focus={open.focus} thread={open.thread}
      canEdit={canEdit} stay={stay} leave={leave} dismiss={dismiss} send={send}
      cycle={choices.length > 1 ? cycle : undefined} count={choices.length}
      switchView={thread => edit(box.mark.id, box.fragment, thread, choices)} />;
  };

  const actions = <Menu open={!!menu} onClose={() => setMenu(undefined)} wanted={menu ?? null} testid="highlight-menu">
    {menu?.mark.author === "agent" ? <>
      <MenuItem onClick={() => { void send("accept", menu.mark); setMenu(undefined); focus(); }}>
        {t("标记为完成", "Mark complete")}</MenuItem>
      <MenuItem onClick={async () => {
        setMenu(undefined);
        const result = await send("return", menu.mark);
        if (result?.id) edit(result.id, menu.fragment);
      }}>{t("添加评论", "Add comment")}</MenuItem>
    </> : menu && <>
      <MenuItem onClick={() => { setMenu(undefined); edit(menu.mark.id, menu.fragment, true); }}>
        {t("查看批注", "View thread")}</MenuItem>
      {menu.mark.canDelete && <MenuItem danger onClick={() => {
        if (menu.mark.needsConfirmation && !menu.confirm) { setMenu({ ...menu, confirm: true }); return; }
        void send("delete", menu.mark, { confirmed: !!menu.confirm }); setMenu(undefined); focus();
      }}>{menu.confirm ? t("为所有人删除？", "Delete for everyone?") : t("删除框选", "Delete highlight")}</MenuItem>}
    </>}
  </Menu>;
  return { open, hover, close, dismiss, stay, edit, context, card, actions };
}

export function undoKey(event: KeyboardEvent) {
  return (event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === "z";
}

/** Native undo owns the draft once typing starts. An untouched empty
 * comment is where focus landed immediately after a highlight gesture. */
export function emptyComment(el: Element) {
  return el instanceof HTMLTextAreaElement && !el.value && !el.dataset.edited;
}
