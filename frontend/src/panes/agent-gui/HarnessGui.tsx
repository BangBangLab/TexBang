import { useRef } from "react";
import { usePublishedHandle } from "../../hooks/useStableHooks";
import { usePick } from "../../i18n";
import { useStore } from "../../store";
import { Button } from "../../ui/Button";
import { Pressable } from "../../ui/controls";
import { DocIcon, HighlightIcon, SearchIcon } from "../../ui/icons";
import Composer, { type ComposerHandle } from "./Composer";
import Transcript from "./Transcript";
import Requests from "./Requests";
import { useGuiSession } from "./useGuiSession";
import "./gui.css";

function Starters({ seed }: { seed: (text: string) => void }) {
  const t = usePick();
  const active = useStore((s) => s.activePath);
  const selected = useStore((s) => s.selected);
  const title = selected ? t("润色选区", "Polish selection") : t("润色文稿", "Polish writing");
  const target = selected ? t("选中的文字", "the selected passage") : active ?? t("文稿", "the manuscript");
  return (
    <div className="nx-gui-starters">
      <Pressable className="nx-welcome-card"
        onClick={() => seed(t(`请润色${target}，保留原意、术语和引用。先列出修改建议。`,
          `Suggest edits to ${target}, preserving the meaning, terminology and citations.`))}>
        <b>{selected ? <HighlightIcon /> : <DocIcon />}{title}</b>
        <span>{t("保留术语和引用", "Keep terms and citations intact")}</span>
      </Pressable>
      <Pressable className="nx-welcome-card"
        onClick={() => seed(t("请检查全文的标签、交叉引用和文献引用，列出需要修正的位置。",
          "Check labels, cross-references and citations. List the locations that need attention."))}>
        <b><SearchIcon />{t("检查引用", "Check references")}</b>
        <span>{t("定位缺失标签和文献条目", "Find missing labels and entries")}</span>
      </Pressable>
    </div>
  );
}

export default function HarnessGui({
  projectId, windowId, label, revision, onReconnect, onConfigure, handleRef,
}: {
  projectId: string;
  windowId: string;
  label: string;
  revision: number;
  onReconnect: () => void;
  onConfigure: () => void;
  handleRef: (handle: ComposerHandle | null) => void;
}) {
  const t = usePick();
  const { session, connection, send } = useGuiSession(projectId, windowId, revision);
  const { busy, ready, rows, pending, usage } = session;
  const composer = useRef<ComposerHandle | null>(null);
  const enabled = connection === "connected" && ready;
  const closed = connection === "closed" || connection === "revoked";
  const bootFailed = !ready && rows.at(-1)?.type === "error";

  usePublishedHandle(handleRef, () => ({
    focus: () => composer.current?.focus(),
    write: (text) => composer.current?.write(text),
  }), []);

  return (
    <section className="nx-agent-gui" data-testid="agent-gui" data-connection={connection} data-ready={enabled}>
      <div className="nx-gui-layout">
        <Transcript
          label={label} rows={rows} busy={busy && enabled && !pending.length}
          welcome={enabled && (
            <Starters seed={(text) => { composer.current?.write(text); composer.current?.focus(); }} />
          )}
        />
        {!enabled && (
          <div className="nx-gui-width nx-gui-status" role="status">
            <span className="t-meta">
              {connection === "revoked" ? t("此窗口已关闭或权限已变更。", "Window closed or access changed.")
                : closed || bootFailed ? t("助手已断开。", "Agent disconnected.")
                : connection === "retrying" ? t("连接中断，正在重连…", "Connection lost. Reconnecting…")
                : t(`正在连接 ${label}…`, `Connecting to ${label}…`)}
            </span>
            {(closed || bootFailed) && connection !== "revoked" && (
              <>
                <Button size="inline" onClick={onConfigure}>{t("配置", "Configure")}</Button>
                <Button size="inline" variant="ghost" data-testid="gui-reconnect" onClick={onReconnect}>
                  {t("重新连接", "Reconnect")}
                </Button>
              </>
            )}
          </div>
        )}
        {connection === "connected" && pending.length > 0 && (
          <div className="nx-gui-width nx-gui-requests">
            {pending.map((request) => <Requests key={request.id} request={request} send={send} />)}
          </div>
        )}
        {enabled && usage && !pending.length && (
          <p className="nx-gui-width nx-gui-usage t-meta text-ink-3">
            {t(`输入 ${usage.inputTokens.toLocaleString()} · 输出 ${usage.outputTokens.toLocaleString()} tokens`,
              `${usage.inputTokens.toLocaleString()} input · ${usage.outputTokens.toLocaleString()} output tokens`)}
          </p>
        )}
        <Composer projectId={projectId} label={label} session={session} enabled={enabled}
          send={send} handleRef={(handle) => { composer.current = handle; }} />
      </div>
    </section>
  );
}
