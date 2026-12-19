import { usePublishedHandle } from "../../hooks/useStableHooks";
import { usePick } from "../../i18n";
import { IconButton } from "../../ui/Button";
import { CheckIcon, CloseIcon, HistoryIcon, PlusIcon, SearchIcon } from "../../ui/icons";
import { MenuDivider, MenuHeader, MenuItem } from "../../ui/Menu";
import type { Draft } from "./draft";
import { ControlMenu } from "./ControlMenu";
import type { Session } from "./state";

export type Summary = {
  title: string;
  status: "waiting" | "working" | "draft" | "idle" | "offline";
};

export type Conversations = {
  current: string;
  windows: { id: string; label: string; summary?: Summary }[];
  report: (summary: Summary | null) => void;
  select: (id: string) => void;
  draft?: Draft;
  remember: (draft: Omit<Draft, "provider">) => void;
  history: () => void;
  close?: () => void;
  mutating: boolean;
};

export default function ConversationBar({
  navigation, session, enabled, draft, canStart, onNew, onClose,
}: {
  navigation?: Conversations;
  session: Session;
  enabled: boolean;
  draft: boolean;
  canStart: boolean;
  onNew: () => void;
  onClose: () => void;
}) {
  const t = usePick();
  const first = session.rows.find((row) => row.type === "user");
  const title = first?.text.trim().split("\n", 1)[0].slice(0, 90)
    || first?.attachments?.[0]?.split("/").pop() || "";
  const status = !enabled ? "offline" : session.pending.length ? "waiting"
    : session.busy ? "working" : draft ? "draft" : "idle";
  // Only share a short title and activity changes with sibling windows.
  // Streaming deltas and draft contents stay in this composer.
  usePublishedHandle<Summary>(navigation?.report, () => ({ title, status }), [title, status]);
  const activity = {
    waiting: t("等你回复", "Needs your reply"), working: t("运行中", "Working"),
    draft: t("草稿", "Draft"), offline: t("未连接", "Disconnected"), idle: "",
  };
  const newChat = t("新建会话", "New conversation");
  const start = t("在当前窗口新建会话", "New conversation in this window");
  const hint = canStart ? start : !enabled ? t("等待助手连接", "Waiting for the agent to connect")
    : t("请先完成或停止当前操作", "Finish or stop the current operation first");
  const usage = session.usage;
  const tokens = enabled && usage && !session.pending.length ? t(
    `输入 ${usage.inputTokens.toLocaleString()} · 输出 ${usage.outputTokens.toLocaleString()} tokens`,
    `${usage.inputTokens.toLocaleString()} input · ${usage.outputTokens.toLocaleString()} output tokens`,
  ) : "";
  return (
    <div className="nx-gui-conversations">
      <ControlMenu name="sessions" label={t("切换会话", "Switch conversation")}
        value={title || t("会话", "Conversations")} width={320} icon={<HistoryIcon size={14} />}>
        {(close) => (
          <>
            <MenuItem data-testid="gui-fresh" icon={<PlusIcon size={14} />} disabled={!canStart}
              onClick={() => { close(); onNew(); }}>{start}</MenuItem>
            {navigation && (
              <>
                <MenuItem icon={<SearchIcon size={14} />} data-testid="gui-history"
                  onClick={() => { close(); navigation.history(); }}>
                  {t("历史会话…", "Conversation history…")}
                </MenuItem>
                <MenuDivider />
                <MenuHeader>{t("已打开的会话", "Open conversations")}</MenuHeader>
                {navigation.windows.map(({ id, label, summary }) => {
                  const active = id === navigation.current;
                  const name = summary?.title || newChat;
                  const detail = summary && activity[summary.status];
                  return (
                    <MenuItem role="menuitemradio" key={id} aria-checked={active} title={name}
                      note={[label, detail, active && tokens].filter(Boolean).join(" · ")}
                      hint={active ? <CheckIcon size={14} /> : undefined}
                      onClick={() => { close(); navigation.select(id); }}>
                      <span className="block truncate">{name}</span>
                    </MenuItem>
                  );
                })}
              </>
            )}
            {navigation?.close && (
              <>
                <MenuDivider />
                <MenuItem data-testid="gui-close" danger icon={<CloseIcon size={14} />} disabled={navigation.mutating}
                  onClick={() => { close(); onClose(); }}>{t("关闭当前窗口…", "Close this window…")}</MenuItem>
              </>
            )}
          </>
        )}
      </ControlMenu>
      <IconButton data-testid="gui-new" label={start} title={hint} disabled={!canStart} onClick={onNew}>
        <PlusIcon size={14} />
      </IconButton>
      {tokens && <span className="nx-gui-usage t-meta truncate text-ink-3" title={tokens}>{tokens}</span>}
    </div>
  );
}
