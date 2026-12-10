import { useEffect, useState } from "react";
import api, { type CommentThread } from "../api";
import { usePick } from "../i18n";
import { refreshComments, set, useStore } from "../store";
import { Button } from "../ui/Button";
import { Empty, Pressable } from "../ui/controls";
import { Menu, MenuDivider, MenuItem } from "../ui/Menu";
import { atPointer, claimsRightClick, type Wanted } from "../place-menu";
import { ChevronDownIcon, ChevronRightIcon } from "../ui/icons";
import { colourFor } from "../collab";
import { openedFrom, repliesSaid, whenSaid } from "./CommentCards";

/** The Comments drawer: every thread in the project.
 *
 *  Open threads first, grouped by file in document order, each with the
 *  text it is on, its first message and how many replies, in words. A
 *  thread whose text was deleted stays, struck through, saying where it
 *  last was. Resolved threads are the archive below, folded by default,
 *  where one can be reopened. Any thread, open or resolved, can be
 *  deleted, and the row asks once, because a thread holds other people's
 *  words. A click opens the file at the thread and opens its card. Drawn
 *  on the direction page's Comments section. */
export default function CommentsPanel({
  onOpen,
}: {
  /** Open a file at a line, the way a search hit does. */
  onOpen: (path: string, line: number) => void;
}) {
  const t = usePick();
  const threads = useStore((s) => s.comments);
  const projectId = useStore((s) => s.projectId);
  const [showResolved, setShowResolved] = useState(false);
  const [asking, setAsking] = useState<string | null>(null);
  /** A row's right-click menu: which thread, and where. */
  const [menu, setMenu] = useState<{ id: string; at: Wanted } | null>(null);
  const [writing, setWriting] = useState(false);
  /** The reply to the reviewers, written from the open threads into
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
  }, [projectId]);

  const open = threads.filter((thread) => !thread.resolved?.at);
  const resolved = threads.filter((thread) => thread.resolved?.at);

  const act = async (what: "resolve" | "reopen" | "delete", thread: CommentThread) => {
    if (!projectId) return;
    try {
      if (what === "delete") await api.deleteComment(projectId, thread.id);
      else await api.resolveComment(projectId, thread.id, what === "resolve");
      await refreshComments(projectId);
    } catch (error: any) {
      set({ error: error.message });
    } finally {
      setAsking(null);
    }
  };

  const row = (thread: CommentThread) => {
    const first = thread.messages[0];
    const done = Boolean(thread.resolved?.at);
    const openThread = () => {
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
          if (!claimsRightClick(event)) return;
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
          <span className="nx-comment-row-quote t-meta">{thread.quote}</span>
          {first ? <span className="nx-comment-row-body">{first.body}</span> : null}
        </Pressable>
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
          <span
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
                <Button size="inline" variant="danger" onClick={() => setAsking(thread.id)}
                  data-testid="comment-row-delete">
                  {t("删除", "Delete")}
                </Button>
              </>
            )}
          </span>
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
        const done = Boolean(thread.resolved?.at);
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
            <MenuDivider />
            {/* Asks on the row, For everyone?, as the row's own Delete does. */}
            <MenuItem
              danger
              onClick={() => {
                setMenu(null);
                setAsking(thread.id);
              }}
            >
              {t("删除…", "Delete…")}
            </MenuItem>
          </Menu>
        );
      })()}
    </div>
    {open.length ? (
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
