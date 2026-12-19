import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { agentName } from "../../agent-name";
import api, { type SavedConversation } from "../../api";
import { usePick } from "../../i18n";
import { Button, IconButton } from "../../ui/Button";
import { Field, Pressable } from "../../ui/controls";
import { HarnessIcon } from "../../ui/HarnessIcons";
import { ArrowLeftIcon, CloseIcon, DocIcon, SearchIcon } from "../../ui/icons";
import { Sheet } from "../../ui/Sheet";
import { emptySession, receive, type Row, type Snapshot } from "./state";
import Transcript from "./Transcript";
import "./gui.css";

type Props = {
  projectId: string;
  full: boolean;
  onClose: () => void;
  onResume: (chat: SavedConversation) => void;
};

function Preview({ projectId, chat }: { projectId: string; chat: SavedConversation }) {
  const t = usePick();
  const [pages, setPages] = useState([0]);
  const [rows, setRows] = useState<Row[]>([]);
  const [before, setBefore] = useState(0);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setFailed(false);
    api.savedAgentTranscript<Snapshot["events"][number]>(projectId, chat.id, pages.at(-1)!)
      .then((data) => {
        if (cancelled) return;
        setRows(data.events.reduce(receive, emptySession).rows);
        setBefore(data.before);
      })
      .catch(() => { if (!cancelled) setFailed(true); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [projectId, chat.id, pages]);

  return (
    <>
      <div className="nx-agent-gui flex flex-col rounded">
        {loading || failed ? (
          <p className="p-3 t-meta" role="status">
            {failed ? t("无法读取此会话。", "Could not load this conversation.") : t("正在读取…", "Loading…")}
          </p>
        ) : <Transcript rows={rows} label={agentName(chat.provider)} busy={false} welcome={null} />}
      </div>
      {(!!before || pages.length > 1) && (
        <div className="flex flex-wrap justify-between">
          <Button disabled={loading || !before} onClick={() => setPages([...pages, before])}>
            {t("更早的消息", "Earlier messages")}
          </Button>
          <Button disabled={loading || pages.length <= 1} onClick={() => setPages(pages.slice(0, -1))}>
            {t("较新的消息", "Newer messages")}
          </Button>
        </div>
      )}
    </>
  );
}

export default function HistorySheet({ projectId, full, onClose, onResume }: Props) {
  const t = usePick();
  const [selected, setSelected] = useState<SavedConversation | null>(null);
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [items, setItems] = useState<SavedConversation[]>([]);
  const [more, setMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setFailed(false);
    const timer = window.setTimeout(() => {
      api.agentHistory(projectId, search, offset).then((result) => {
        if (cancelled) return;
        setItems((old) => offset ? [...old, ...result.conversations] : result.conversations);
        setMore(result.more);
      }).catch(() => { if (!cancelled) setFailed(true); })
        .finally(() => { if (!cancelled) setLoading(false); });
    }, search && !offset ? 160 : 0);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [projectId, search, offset]);

  const heading = t("历史会话", "Conversation history");
  const placeholder = t("搜索本项目的会话标题", "Search conversation titles in this project");
  const date = new Intl.DateTimeFormat(t("zh-CN", "en"), { dateStyle: "medium", timeStyle: "short" });
  return createPortal(
    <Sheet open onClose={onClose} label={heading} testid="gui-history-sheet" width={580}
      className="nx-gui-history">
      <div className="flex min-w-0 items-center gap-2">
        {selected && (
          <IconButton label={t("返回会话列表", "Back to conversations")} onClick={() => setSelected(null)}>
            <ArrowLeftIcon />
          </IconButton>
        )}
        <h2 className="t-ui min-w-0 flex-1 truncate font-semibold" title={selected?.title}>
          {selected?.title ?? heading}
        </h2>
        <IconButton label={t("关闭", "Close")} onClick={onClose}><CloseIcon /></IconButton>
      </div>
      {full && !selected?.windowId && (
        <p className="t-meta text-ink-3">
          {t("所有窗口都已打开。可先查看记录，关闭一个窗口后再继续对话。",
            "All windows are open. You can still read history. Close a window to resume another chat.")}
        </p>
      )}
      {selected ? (
        <>
          <Preview projectId={projectId} chat={selected} />
          <div className="flex justify-end">
            <Button variant="pen" disabled={full && !selected.windowId} onClick={() => onResume(selected)}>
              {selected.windowId ? t("切换到会话", "Switch to chat") : t("继续会话", "Resume chat")}
            </Button>
          </div>
        </>
      ) : (
        <>
          <Field type="search" autoFocus leading={<SearchIcon />} placeholder={placeholder} aria-label={placeholder}
            value={search} maxLength={120} onChange={(event) => {
              setSearch(event.target.value);
              setOffset(0);
              setItems([]);
              setMore(false);
            }} />
          <ul className="min-h-0 flex-1 overflow-auto overscroll-contain" aria-busy={loading}>
            {items.map((chat) => (
              <li key={chat.id} className="flex items-center gap-1">
                <Pressable className="nx-gui-history-item" data-testid="gui-history-item" title={chat.title}
                  onClick={() => full && !chat.windowId ? setSelected(chat) : onResume(chat)}>
                  <HarnessIcon provider={chat.provider} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate t-ui">{chat.title}</span>
                    <span className="block t-meta text-ink-3">
                      {agentName(chat.provider)} · {date.format(chat.updated)}
                      {chat.windowId && <span className="text-pen"> · {t("已打开", "Open")}</span>}
                    </span>
                  </span>
                </Pressable>
                <IconButton data-testid="gui-history-preview" onClick={() => setSelected(chat)}
                  label={t(`查看记录 · ${chat.title}`, `Read transcript · ${chat.title}`)}><DocIcon /></IconButton>
              </li>
            ))}
            {!loading && !failed && more && (
              <li><Button onClick={() => setOffset(items.length)}>{t("显示更多", "Show more")}</Button></li>
            )}
          </ul>
          {(loading || failed || !items.length) && (
            <p role="status" className="t-meta text-ink-3">
              {loading ? t("正在读取…", "Loading…") : failed ? t("无法读取历史会话。", "Could not load history.")
                : search ? t("没有匹配的会话。", "No matching conversations.")
                : t("本项目还没有保存的会话。", "No saved conversations in this project.")}
            </p>
          )}
        </>
      )}
    </Sheet>,
    document.getElementById("root") ?? document.body,
  );
}
