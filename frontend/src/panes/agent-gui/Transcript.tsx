import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { copyText } from "../../copy-path";
import { usePick } from "../../i18n";
import { handlers, useStore } from "../../store";
import { findNode } from "../../tree";
import { Button, IconButton } from "../../ui/Button";
import { Chip, Pressable } from "../../ui/controls";
import {
  BoltIcon, CheckIcon, ChevronDownIcon, ChevronRightIcon, CloseIcon, FileIcon, PencilIcon, TerminalIcon,
} from "../../ui/icons";
import Patch from "../Patch";
import Prose from "../prose";
import type { Change, Row, Tool } from "./state";
import { groupRows, summarizeRun, type Activity } from "./tool-runs";

function OpenFile({ path }: { path: string }) {
  const t = usePick();
  const root = useStore((s) => s.projectRoot);
  const relative = root && path.startsWith(root + "/")
    ? path.slice(root.length + 1) : path.replace(/^\.\//, "");
  const exists = useStore((s) => findNode(s.tree, relative)?.type === "file");
  if (!exists) return null;
  return (
    <Button size="inline" icon={<FileIcon size={12} />} onClick={() => handlers.onOpenFile?.(relative)}>
      <span className="truncate">{t(`打开 ${relative}`, `Open ${relative}`)}</span>
    </Button>
  );
}

type Disclosure = { open: boolean; toggle: React.MouseEventHandler<HTMLButtonElement> };

function ToolCall({ row, open, toggle }: { row: Tool } & Disclosure) {
  const t = usePick();
  const running = row.status === "running";
  const failed = row.status === "failed";
  const status = running ? t("执行中", "Running") : failed ? t("未完成", "Unfinished") : t("已完成", "Completed");
  return (
    <div className="nx-tool-run" data-testid="gui-tool" data-status={row.status}>
      <Pressable
        className="nx-tool-line"
        onClick={toggle}
        aria-expanded={open}
        title={status}
      >
        {running ? <i className="nx-working nx-gui-dot" /> : failed
          ? <CloseIcon size={12} className="text-error" />
          : <CheckIcon size={12} className="text-ok" />}
        <span className="sr-only">{status}</span>
        <span className="truncate">{row.name || t("工具", "Tool")}</span>
        <span className="t-code-sm min-w-0 flex-1 truncate">{row.path || row.detail}</span>
        {open ? <ChevronDownIcon size={12} /> : <ChevronRightIcon size={12} />}
      </Pressable>
      {open && (
        <div className="nx-gui-output t-code-sm">
          {row.path && <OpenFile path={row.path} />}
          {row.detail && <pre>{row.detail}</pre>}
          {row.output && <pre>{row.output}</pre>}
          {!row.detail && !row.output && <span>{status}</span>}
        </div>
      )}
    </div>
  );
}

function FileChange({ row, open, toggle }: { row: Change } & Disclosure) {
  const t = usePick();
  const counts = useMemo(() => {
    let added = 0, removed = 0;
    for (const line of row.diff.split("\n")) {
      if (line.startsWith("+") && !line.startsWith("+++ ")) added++;
      if (line.startsWith("-") && !line.startsWith("--- ")) removed++;
    }
    return { added, removed };
  }, [row.diff]);
  return (
    <div data-testid="gui-diff">
      <Pressable className="nx-diff" aria-expanded={open} onClick={toggle}>
        {open ? <ChevronDownIcon size={12} /> : <ChevronRightIcon size={12} />}
        <span className="truncate">{row.path || t("查看修改", "Review changes")}</span>
        <span className="nx-diff-counts">
          <span className="text-ok">+{counts.added}</span>
          <span className="text-error">−{counts.removed}</span>
        </span>
      </Pressable>
      {open && (
        <>
          {row.path && <OpenFile path={row.path} />}
          <Patch text={row.diff} testId="gui-patch" />
        </>
      )}
    </div>
  );
}

function RunSummary({ summary, open, toggle }: { summary: ReturnType<typeof summarizeRun> } & Disclosure) {
  const t = usePick();
  const { fileCount, editCount, commandCount, other, editing, executing, calling, failed } = summary;
  const Icon = editCount ? PencilIcon : commandCount ? TerminalIcon : BoltIcon;
  const parts: string[] = [];
  if (fileCount) {
    parts.push(t(`${editing ? "正在编辑" : "编辑了"} ${fileCount} 个文件`,
      `${editing ? "Editing" : "Edited"} ${fileCount} file${fileCount === 1 ? "" : "s"}`));
  } else if (editCount) {
    parts.push(t(`${editing ? "正在进行 " : ""}${editCount} 次编辑`,
      `${editing ? "Making " : ""}${editCount} edit${editCount === 1 ? "" : "s"}`));
  }
  if (commandCount) {
    parts.push(t(`${executing ? "正在执行" : "执行了"} ${commandCount} 条命令`,
      `${executing ? "Running" : "Ran"} ${commandCount} command${commandCount === 1 ? "" : "s"}`));
  }
  if (other) {
    parts.push(t(`${calling ? "正在调用" : "调用了"} ${other} 次${parts.length ? "其他" : ""}工具`,
      `${calling ? "Running" : "Made"} ${other}${parts.length ? " other" : ""} tool call${other === 1 ? "" : "s"}`));
  }
  return (
    <Pressable className="nx-tool-line nx-gui-summary" data-testid="gui-tool-summary"
      aria-expanded={open} onClick={toggle}>
      <Icon size={14} />
      <span>
        {parts.join(t("，", " · "))}
        {failed > 0 && <span className="text-error">{t(` · ${failed} 项未完成`, ` · ${failed} unfinished`)}</span>}
      </span>
      {open ? <ChevronDownIcon size={12} /> : <ChevronRightIcon size={12} />}
    </Pressable>
  );
}

// Keep an inspected call visible when the next tool turns it into a group.
// Collapsed groups never mount their individual outputs or parse their diffs.
const ToolRun = memo(function ToolRun({ items, inspect }: {
  items: Activity; inspect: (button: HTMLButtonElement) => void;
}) {
  const [open, setOpen] = useState(false);
  const [details, setDetails] = useState(new Set<number>());
  const summary = summarizeRun(items);
  const grouped = summary.count > 1;
  function toggleGroup(event: React.MouseEvent<HTMLButtonElement>) {
    if (!open) inspect(event.currentTarget);
    setOpen(!open);
  }
  function toggleDetail(index: number, button: HTMLButtonElement) {
    const next = new Set(details);
    if (!next.delete(index)) {
      inspect(button);
      next.add(index);
    }
    if (!grouped) setOpen(next.size > 0);
    setDetails(next);
  }
  return (
    <div className="nx-tool-run">
      {grouped && <RunSummary summary={summary} open={open} toggle={toggleGroup} />}
      {(!grouped || open) && (
        <div className="nx-gui-activity" data-grouped={grouped}>
          {items.map((row, index) => {
            const control: Disclosure = {
              open: details.has(index), toggle: (event) => toggleDetail(index, event.currentTarget),
            };
            return row.type === "tool"
              ? <ToolCall key={index} row={row} {...control} />
              : <FileChange key={index} row={row} {...control} />;
          })}
        </div>
      )}
    </div>
  );
}, (prev, next) => prev.inspect === next.inspect && prev.items.length === next.items.length
  && prev.items.every((item, i) => item === next.items[i]));

function Copy({ text }: { text: string }) {
  const t = usePick();
  const [copied, setCopied] = useState<boolean | null>(null);
  useEffect(() => {
    if (copied === null) return;
    const timer = window.setTimeout(() => setCopied(null), 1800);
    return () => window.clearTimeout(timer);
  }, [copied]);
  return (
    <Button size="inline" className="nx-gui-copy" onClick={() => void copyText(text).then(setCopied)}>
      {copied === null ? t("复制", "Copy") : copied ? t("已复制", "Copied") : t("复制失败", "Copy failed")}
    </Button>
  );
}

const Message = memo(function Message({ row, label }: { row: Exclude<Row, Tool | Change>; label: string }) {
  const t = usePick();
  switch (row.type) {
    case "user":
      return (
        <div className="nx-gui-user" data-testid="gui-user">
          {row.attachments?.map((path) => (
            <Chip mono key={path}><span className="truncate">{path.split("/").pop()}</span></Chip>
          ))}
          <p className="whitespace-pre-wrap">{row.text}</p>
        </div>
      );
    case "text":
      return (
        <article className="nx-turn nx-turn-wrap" data-testid="gui-response">
          <div className="t-meta mb-1 flex items-center justify-between font-medium text-pen">
            {label}
            <Copy text={row.text} />
          </div>
          <Prose text={row.text} />
        </article>
      );
    case "error":
      return <p className="t-ui text-error" role="alert">{row.message}</p>;
    case "done":
      if (row.status === "completed") return null;
      return row.status === "interrupted"
        ? <p className="nx-quiet-line">{t("已停止生成。", "Stopped.")}</p>
        : <p className="t-ui text-error" role="alert">{row.message || t("生成失败。", "The turn failed.")}</p>;
  }
});

export default function Transcript({
  rows, label, busy, welcome,
}: {
  rows: Row[];
  label: string;
  busy: boolean;
  welcome: React.ReactNode;
}) {
  const t = usePick();
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const [away, setAway] = useState(false);
  const groups = useMemo(() => groupRows(rows), [rows]);
  const last = groups.at(-1);
  const toolRunning = Array.isArray(last) && last.some((row) => row.type === "tool" && row.status === "running");

  // Reveal the first rows below a disclosure near the bottom. Further up
  // the page, keep the heading under the pointer even for a very long run.
  const opening = useRef<HTMLButtonElement | null>(null);
  const inspect = useCallback((button: HTMLButtonElement) => { opening.current = button; }, []);
  const checkPosition = useCallback(() => {
    const pane = scroller.current!;
    if (!pane.clientHeight) return;
    following.current = pane.scrollHeight - pane.scrollTop - pane.clientHeight < 32;
    setAway(!following.current);
  }, []);

  // Follow tokens and later KaTeX layout changes only while the writer
  // stays at the bottom. A hidden tab has no measurable scroll position.
  useLayoutEffect(() => {
    const pane = scroller.current!;
    const follow = () => {
      if (opening.current) {
        opening.current.scrollIntoView({ block: "nearest", inline: "nearest" });
        opening.current = null;
        checkPosition();
      } else if (following.current && pane.clientHeight) {
        pane.scrollTop = pane.scrollHeight;
      } else {
        checkPosition();
      }
    };
    follow();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(follow);
    observer.observe(content.current!);
    observer.observe(pane);
    return () => observer.disconnect();
  }, [checkPosition]);

  useLayoutEffect(() => {
    if (rows.at(-1)?.type === "user" || !rows.length) {
      following.current = true;
      setAway(false);
      const pane = scroller.current!;
      pane.scrollTop = pane.scrollHeight;
    }
  }, [rows]);

  return (
    <div className="relative min-h-0 flex-1">
      <div
        ref={scroller}
        data-testid="gui-log"
        className="h-full overflow-y-auto overscroll-contain"
        aria-label={t(`${label} 对话`, `Conversation with ${label}`)}
        role="log"
        aria-live="off"
        onScroll={checkPosition}
      >
        <div ref={content} className="nx-gui-transcript nx-gui-width">
          {!rows.length && welcome}
          {groups.map((row, index) => Array.isArray(row)
            ? <ToolRun key={`${index}:${row[0].id}`} items={row} inspect={inspect} />
            : <Message key={index} row={row} label={label} />)}
          {busy && !toolRunning && (
            <div className="nx-quiet-line" role="status">
              <i className="nx-working nx-gui-dot" />{t("处理中…", "Working…")}
            </div>
          )}
        </div>
      </div>
      {away && (
        <IconButton
          className="nx-gui-latest"
          label={t("转到最新消息", "Go to latest message")}
          onClick={() => { scroller.current!.scrollTop = scroller.current!.scrollHeight; }}
        >
          <ChevronDownIcon />
        </IconButton>
      )}
    </div>
  );
}
