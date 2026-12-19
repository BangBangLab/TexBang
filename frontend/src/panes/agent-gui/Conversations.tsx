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
  create: () => void;
  draft?: Draft;
  remember: (draft: Omit<Draft, "provider">) => void;
  history: () => void;
  close?: () => void;
  limit: number;
  full: boolean;
  mutating: boolean;
};

export default function ConversationBar({
  navigation, session, enabled, draft, canStart, onConfirm,
}: {
  navigation?: Conversations;
  session: Session;
  enabled: boolean;
  draft: boolean;
  canStart: boolean;
  onConfirm: (action: "fresh" | "close") => void;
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
  const full = navigation?.full;
  const limit = navigation && full ? t(
    `已打开 ${navigation.limit} 个助手窗口。请先关闭一个窗口。`,
    `All ${navigation.limit} agent windows are open. Close one to start another.`,
  ) : undefined;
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
            {navigation && (
              <>
                <MenuItem icon={<PlusIcon size={14} />} disabled={full || navigation.mutating} note={limit}
                  onClick={() => { close(); navigation.create(); }}>{newChat}</MenuItem>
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
                <MenuDivider />
              </>
            )}
            <MenuItem data-testid="gui-fresh" icon={<PlusIcon size={14} />} disabled={!canStart}
              onClick={() => { close(); onConfirm("fresh"); }}>{t("在此窗口另起会话…", "Start fresh in this window…")}</MenuItem>
            {navigation?.close && (
              <MenuItem data-testid="gui-close" danger icon={<CloseIcon size={14} />} disabled={navigation.mutating}
                onClick={() => { close(); onConfirm("close"); }}>{t("关闭当前窗口…", "Close this window…")}</MenuItem>
            )}
          </>
        )}
      </ControlMenu>
      {navigation && (
        <IconButton data-testid="gui-new" label={newChat} title={limit ?? newChat} size="sm"
          disabled={full || navigation.mutating} onClick={navigation.create}><PlusIcon size={14} /></IconButton>
      )}
      {tokens && <span className="nx-gui-usage t-meta truncate text-ink-3" title={tokens}>{tokens}</span>}
    </div>
  );
}
