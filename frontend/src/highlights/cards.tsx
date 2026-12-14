import { useEffect, useRef, useState, type RefObject } from "react";
import { usePick } from "../i18n";
import { Menu, MenuItem } from "../ui/Menu";
import { toShell } from "../viewport";
import CommentCard from "./CommentCard";
import type { Anchor, Mark, Rect } from "./geometry";
import type { ReviewActions } from "./review";

type Open = { id: string; fragment: number; focus: boolean };

/** Pane adapters supply the anchor rectangle and where focus belongs after
 * dismissal. Editing, dismissal, hover grace and review actions are shared. */
export function useCards(
  { canEdit, send }: ReviewActions, plane: RefObject<HTMLDivElement | null>, focus: () => void,
) {
  const t = usePick();
  const [open, setOpen] = useState<Open>();
  const [menu, setMenu] = useState<{ mark: Mark; fragment: number; left: number; top: number }>();
  const hide = useRef(0);
  const stay = () => { window.clearTimeout(hide.current); hide.current = 0; };
  useEffect(() => () => window.clearTimeout(hide.current), []);
  const close = () => { stay(); setOpen(undefined); };
  const leave = () => {
    if (hide.current) return;
    hide.current = window.setTimeout(() => {
      hide.current = 0;
      if (!plane.current?.querySelector(":focus")) setOpen(undefined);
    }, 240);
  };
  const edit = (id: string, fragment = 0) => { stay(); setOpen({ id, fragment, focus: true }); };
  const hover = (id?: string, fragment = 0) => {
    if (menu || document.querySelector(".nx-highlight-card:focus-within")) return;
    if (!id) { if (open) leave(); return; }
    stay();
    if (id !== open?.id || fragment !== open.fragment) setOpen({ id, fragment, focus: false });
  };
  const context = (mark: Mark, fragment: number, x: number, y: number) => {
    close();
    setMenu({ mark, fragment, left: toShell(x), top: toShell(y) });
  };
  const card = (box: Anchor | undefined, area: Rect) => box && open && !menu &&
    <CommentCard key={box.mark.id} box={box} area={area} focus={open.focus} canEdit={canEdit}
      stay={stay} leave={leave} onSave={comment => void send("comment", box.mark, { comment })}
      onClear={() => { close(); focus(); void send("clear", box.mark); }} />;

  const actions = <Menu open={!!menu} onClose={() => setMenu(undefined)} wanted={menu ?? null} testid="highlight-menu">
    {menu?.mark.author === "agent" ? <>
      <MenuItem onClick={() => { void send("accept", menu.mark); setMenu(undefined); focus(); }}>
        {t("标记为完成", "Mark complete")}</MenuItem>
      <MenuItem onClick={async () => {
        setMenu(undefined);
        const result = await send("return", menu.mark);
        if (result?.id) edit(result.id, menu.fragment);
      }}>{t("添加评论", "Add comment")}</MenuItem>
    </> : menu && <MenuItem onClick={() => {
      void send("delete", menu.mark); setMenu(undefined); focus();
    }}>{t("删除框选", "Delete highlight")}</MenuItem>}
  </Menu>;
  return { open, hover, close, stay, edit, context, card, actions };
}

export function undoKey(event: KeyboardEvent) {
  return (event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === "z";
}

/** Native undo owns the draft once typing starts. An untouched empty
 * comment is where focus landed immediately after a highlight gesture. */
export function emptyComment(el: Element) {
  return el instanceof HTMLTextAreaElement && !el.value && !el.dataset.edited;
}
