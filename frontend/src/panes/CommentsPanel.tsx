import { useEffect, useRef, useState } from "react";
import api, { type CommentThread } from "../api";
import { usePick } from "../i18n";
import { refreshComments, set, useStore } from "../store";
import { Button } from "../ui/Button";
import { Empty, Pressable } from "../ui/controls";
import { Menu, MenuDivider, MenuItem } from "../ui/Menu";
import { atPointer, claimsRightClick, type Wanted } from "../place-menu";
import { ChevronDownIcon, ChevronRightIcon } from "../ui/icons";
import { colourFor } from "../collab";
import { rebindNext } from "../highlights/tool";
import { command } from "../highlights/review";
import { undoKey } from "../highlights/cards";
import { Messages, Suggestion, openedFrom, repliesSaid, whenSaid } from "./CommentCards";

/** The project index of the same annotations rendered in each reader. */
export default function CommentsPanel({
  onOpen,
}: {
  /** Open a file at a line, the way a search hit does. */
  onOpen: (path: string, line: number) => void;
}) {
  const t = usePick();
  const threads = useStore((s) => s.comments);
  const projectId = useStore((s) => s.projectId);
  const canEdit = useStore(s => s.canEdit);
  const history = useStore(s => s.historyChanged);
  const [filter, setFilter] = useState("all");
  const [expanded, setExpanded] = useState("");
  const undoDocument = useRef("");
  const [showResolved, setShowResolved] = useState(false);
  const [asking, setAsking] = useState<string | null>(null);
  /** A row's right-click menu: which thread, and where. */
  const [menu, setMenu] = useState<{ id: string; at: Wanted } | null>(null);
  const [writing, setWriting] = useState(false);
  /** The reply to the reviewers, written from open discussions into
   *  reply.tex, which then opens: new points go in before its end, and an
   *  answer already typed there stays. */
  const writeLetter = async () => {
    if (!projectId) return;
    setWriting(true);
    try {
      const answer = await api.writeReplyLetter(projectId);
      onOpen(answer.path, 1);
    } catch (error: any) {
      set({
        error: t(
          `无法生成审稿回复信：${error?.message ?? error}`,
          `Could not write the reply letter: ${error?.message ?? error}`,
        ),
      });
    } finally {
      setWriting(false);
    }
  };

  useEffect(() => {
    if (projectId) void refreshComments(projectId);
  }, [projectId, history]);

  const filters = [
    ["all", t("全部", "All")], ["open", t("待处理", "Pending")],
    ["modified", t("已修改", "Modified")], ["discussion", t("讨论", "Discussion")],
  ];
  const active = threads.filter(thread => thread.status !== "resolved");
  const open = active.filter(thread => filter === "all" ||
    (thread.purpose === "discussion" ? filter === "discussion" : thread.status === filter));
  const resolved = threads.filter(thread => thread.status === "resolved");
  const letter = active.some(thread => thread.purpose === "discussion" && !thread.detached &&
    thread.messages.some(m => m.body.trim()));

  useEffect(() => {
    const outside = (e: PointerEvent) => {
      if (!(e.target as Element).closest('[data-testid="comments-panel"],[data-testid="comment-row-menu"]'))
        undoDocument.current = "";
    };
    const undo = (e: KeyboardEvent) => {
      if (!projectId || !undoDocument.current || !undoKey(e) || e.defaultPrevented ||
          (e.target as Element).closest("input, textarea, [contenteditable=true]")) return;
      e.preventDefault();
      void command(projectId, undoDocument.current, "undo").then(() => refreshComments(projectId))
        .catch(error => set({ error: error.message }));
    };
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("keydown", undo, true);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("keydown", undo, true);
    };
  }, [projectId]);

  const act = async (what: "resolve" | "reopen" | "delete" | "purpose", thread: CommentThread) => {
    if (!projectId || !canEdit) return;
    if (what === "delete" && thread.needsConfirmation && asking !== thread.id) {
      setAsking(thread.id);
      return;
    }
    undoDocument.current = thread.document;
    try {
      const op = what === "resolve" && thread.status === "modified" ? "accept" : what;
      await command(projectId, thread.document, op, thread, {
        confirmed: asking === thread.id, purpose: thread.purpose === "revision" ? "discussion" : "revision",
      });
      await refreshComments(projectId);
    } catch (error: any) {
      set({ error: error.message });
    } finally {
      setAsking(null);
    }
  };

  const row = (thread: CommentThread) => {
    const first = thread.messages[0];
    const done = thread.status === "resolved";
    const openThread = () => {
      if (done || thread.detached) {
        setExpanded(current => current === thread.id ? "" : thread.id);
        return;
      }
      onOpen(thread.path, thread.line);
      if (!thread.detached && !done) set({ openThread: thread.id });
    };
    return (
      // A plain div holding siblings, as the Build drawer's rows are: a
      // role="button" row with Resolve and Delete inside it was axe's
      // `nested-interactive`, and a screen reader could not reach them
      // (Q-050). The row's own job, opening the thread, is a real button
      // over the quote and the text; a press anywhere else on the row
      // still opens it for the pointer.
      <div
        key={thread.id}
        className="nx-comment-row"
        data-testid="comment-row"
        data-thread={thread.id}
        data-detached={thread.detached || undefined}
        onClick={openThread}
        onContextMenu={(event) => {
          // The row's two buttons, Resolve or Reopen and Delete, at the
          // pointer; a button keeps its own right-click.
          if (!canEdit || !claimsRightClick(event)) return;
          if ((event.target as HTMLElement).closest(".nx-row-actions")) return;
          event.preventDefault();
          setMenu({ id: thread.id, at: atPointer(event, event.currentTarget, 200) });
        }}
      >
        <Pressable
          type="button"
          className="nx-comment-row-open"
          data-testid="comment-row-open"
          onClick={(event) => {
            event.stopPropagation();
            if (!thread.detached && !done) openedFrom(event.currentTarget);
            openThread();
          }}
        >
          <span className="nx-comment-row-quote t-meta">
            {thread.purpose === "discussion" ? t("讨论", "Discussion") :
              thread.status === "modified" ? t("已修改", "Modified") : done ? t("已解决", "Resolved") : t("待处理", "Pending")}
            {" · "}{thread.line} · {thread.quote || t("间距", "Spacing")}
          </span>
          {first && <span className="nx-comment-row-body">{thread.comment ?? thread.messages.at(-1)?.body}</span>}
        </Pressable>
        {expanded === thread.id && (done || thread.detached) && <div className="p-1" onClick={e => e.stopPropagation()}>
          {thread.history.map(h => <div key={h.round} className="nx-comment-quote t-meta">
            {t(`第 ${h.round} 轮`, `Round ${h.round}`)} · {h.quotes.join(" … ")}{h.suggestion && " → " + h.suggestion}
          </div>)}
          <Messages mark={thread} /><Suggestion mark={thread} />
          {projectId && canEdit && !done && thread.status === "open" && !thread.suggestion &&
            <Button size="inline" data-testid="comment-rebind" onClick={() => {
              onOpen(thread.path, thread.line);
              rebindNext(projectId, thread);
            }}>{t("重新定位", "Rebind")}</Button>}
        </div>}
        <div className="nx-comment-row-meta t-meta">
          {first ? (
            <span className="min-w-0 truncate" style={first.mine ? undefined : { color: colourFor(first.name) }}>
              {first.mine ? t("你", "You") : first.name}
            </span>
          ) : null}
          {done ? (
            <span>
              {t(
                `已由${thread.resolved.mine ? "你" : thread.resolved.name || "协作者"}${thread.resolved.accepted ? "采纳" : "解决"}，${whenSaid(thread.resolved.at ?? 0)}`,
                `${thread.resolved.accepted ? "Accepted" : "Resolved"} by ${thread.resolved.mine ? "you" : thread.resolved.name || "a collaborator"}, ${whenSaid(thread.resolved.at ?? 0)}`,
              )}
            </span>
          ) : thread.detached ? (
            <span className="text-ink-2">
              {t(`所选文本已删除，最后位于第 ${thread.line} 行`, `Its text was deleted, last at line ${thread.line}`)}
            </span>
          ) : (
            <>
              {/* Each short fact whole: the row's actions keep their width
                  while unseen, and a reply count beside the name and the
                  time wrapped every word in its own column, "1 / reply",
                  "04:11 / AM". The long sentences above may wrap. */}
              {thread.suggestion ? (
                <span className="whitespace-nowrap" data-testid="comment-row-suggested">
                  {t("修改建议", "Suggested")}
                </span>
              ) : null}
              {repliesSaid(thread) ? <span className="whitespace-nowrap">{repliesSaid(thread)}</span> : null}
              <span className="whitespace-nowrap tabular-nums">{whenSaid(thread.created)}</span>
            </>
          )}
          <span className="flex-1" />
          {canEdit && <span
            className="nx-row-actions flex items-center gap-0.5"
            data-always={asking === thread.id || undefined}
            onClick={(event) => event.stopPropagation()}
          >
            {asking === thread.id ? (
              <>
                <span className="pr-1 text-ink-2">{t("为所有人删除？", "For everyone?")}</span>
                <Button size="inline" variant="danger" onClick={() => void act("delete", thread)}
                  data-testid="comment-row-delete-confirm">
                  {t("删除", "Delete")}
                </Button>
                <Button size="inline" onClick={() => setAsking(null)}>{t("保留", "Keep")}</Button>
              </>
            ) : (
              <>
                <Button size="inline" variant="ghost" onClick={() => void act(done ? "reopen" : "resolve", thread)}
                  data-testid={done ? "comment-row-reopen" : "comment-row-resolve"}>
                  {done ? t("重新打开", "Reopen") : t("解决", "Resolve")}
                </Button>
                {thread.canDelete && <Button size="inline" variant="danger" onClick={() => void act("delete", thread)}
                  data-testid="comment-row-delete">
                  {t("删除", "Delete")}
                </Button>}
              </>
            )}
          </span>}
        </div>
      </div>
    );
  };

  const byFile = new Map<string, CommentThread[]>();
  for (const thread of open) byFile.set(thread.path, [...(byFile.get(thread.path) ?? []), thread]);

  if (!threads.length) {
    return (
      <Empty data-testid="comments-empty">
        {t(
          "选中文本并选择「批注」即可添加备注。项目中的所有成员都能看到并回复。",
          "Select text and choose Comment to leave a note on it. Everyone in the project sees it and can reply.",
        )}
      </Empty>
    );
  }
  return (
    <div className="flex min-h-0 flex-1 flex-col">
    <div className="min-h-0 flex-1 overflow-auto" data-testid="comments-panel">
      <div className="flex flex-wrap gap-1 p-1" data-testid="comment-filters">
        {filters.map(([key, label]) => <Button key={key} size="inline" aria-pressed={filter === key}
          className={filter === key ? "bg-wash text-ink" : undefined}
          onClick={() => setFilter(key)}>{label}</Button>)}
      </div>
      {[...byFile].map(([path, list]) => (
        <section key={path}>
          <div className="nx-comment-file t-code-sm">{path}</div>
          {list.map(row)}
        </section>
      ))}
      {resolved.length ? (
        <section>
          <Pressable
            type="button"
            className="nx-comment-fold"
            aria-expanded={showResolved}
            data-testid="comments-resolved"
            onClick={() => setShowResolved((shown) => !shown)}
          >
            {showResolved ? <ChevronDownIcon size={12} /> : <ChevronRightIcon size={12} />}
            <span>{t("已解决", "Resolved")}</span>
            <span className="flex-1" />
            <span className="t-meta tabular-nums text-ink-3">{resolved.length}</span>
          </Pressable>
          {showResolved ? resolved.map(row) : null}
        </section>
      ) : null}
      {(() => {
        const thread = menu ? threads.find((entry) => entry.id === menu.id) : undefined;
        if (!menu || !thread) return null;
        const done = thread.status === "resolved";
        return (
          <Menu open wanted={menu.at} onClose={() => setMenu(null)} label={t("批注", "Comment")} testid="comment-row-menu" width={200}>
            <MenuItem
              onClick={() => {
                setMenu(null);
                void act(done ? "reopen" : "resolve", thread);
              }}
            >
              {done ? t("重新打开", "Reopen") : t("解决", "Resolve")}
            </MenuItem>
            {!done && thread.canRevise && thread.status === "open" &&
              <MenuItem role="menuitemcheckbox" aria-checked={thread.purpose === "discussion"}
                onClick={() => { setMenu(null); void act("purpose", thread); }}>
                {t("仅用于讨论", "Discussion only")}
              </MenuItem>}
            {thread.canDelete && <MenuDivider />}
            {thread.canDelete && <MenuItem
              danger
              onClick={() => {
                setMenu(null);
                void act("delete", thread);
              }}
            >
              {thread.needsConfirmation ? t("删除…", "Delete…") : t("删除", "Delete")}
            </MenuItem>}
          </Menu>
        );
      })()}
    </div>
    {letter && canEdit ? (
      <div className="nx-drawer-foot">
        <Button
          variant="ghost"
          size="sm"
          data-testid="comments-reply-letter"
          disabled={writing}
          onClick={() => void writeLetter()}
        >
          {writing ? t("正在生成…", "Writing…") : t("生成审稿回复信", "Write the reply letter")}
        </Button>
      </div>
    ) : null}
    </div>
  );
}
