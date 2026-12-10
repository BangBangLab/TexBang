import { useEffect, useState, type ReactNode } from "react";
import api from "../api";
import { useLocale, usePick } from "../i18n";
import { COMPACT_STEPS, duration, limitName, onSubscription, resetWords, tokens } from "./session-words";
import { get, set, useStore } from "../store";
import { ColumnHeader } from "./column-header";
import { Button } from "../ui/Button";
import { ExternalLink, Field, Meter, Row, Stepper, Switch, useLabelId } from "../ui/controls";
import { PageIcon } from "../ui/icons";

type Usage = Awaited<ReturnType<typeof api.usage>>;

/** The Claude session behind the project, as one view of the column:
 *  its name, remote control, how full the conversation is and where it is
 *  summarized, the plan's limits, what the project has used, and the
 *  session itself. Every control here is also somewhere else, the switch
 *  and the stepper in the settings sheet, so this is a place to look and
 *  to change, never the only one. */
export default function SessionView({
  onBack,
  onFold,
  headerTrailing,
  usage,
}: {
  onBack: () => void;
  onFold?: () => void;
  headerTrailing?: ReactNode;
  usage: Usage | null;
}) {
  const locale = useLocale();
  const t = usePick();
  const projectId = useStore((s) => s.projectId);
  const session = useStore((s) => s.session);
  const [name, setName] = useState(session?.name ?? "");
  const [failed, setFailed] = useState("");
  const [copied, setCopied] = useState("");
  const remoteLabel = useLabelId();
  const [pages, setPages] = useState<{ name: string; modified: number }[] | null>(null);

  useEffect(() => {
    if (!projectId) return;
    let live = true;
    api.pages(projectId).then((answer) => live && setPages(answer.pages)).catch(() => live && setPages([]));
    return () => {
      live = false;
    };
  }, [projectId]);

  useEffect(() => {
    if (!projectId) return;
    let cancelled = false;
    api.agentSession(projectId).then((answer) => {
      if (cancelled) return;
      set({ session: answer });
      setName(answer.name ?? "");
    }).catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  const change = async (what: { name?: string; remote?: boolean }) => {
    if (!projectId) return;
    setFailed("");
    try {
      const answer = await api.setAgentSession(projectId, what);
      set({ session: answer });
      setName(answer.name ?? "");
    } catch (error: any) {
      setFailed(error.message);
    }
  };

  const copy = async (text: string, which: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(which);
    } catch {
      setCopied("");
    }
  };

  const remote = session?.remote;
  const context = session?.context;
  const compactAt = session?.compactPercent ?? 60;
  const subscription = onSubscription(session);
  const totals = usage?.usage;

  return (
    <div className="flex h-full min-h-0 flex-col" data-testid="session-view">
      <ColumnHeader title={t("当前会话", "This session")} onBack={onBack} backLabel={t("返回对话", "Back to the conversation")} backTestid="session-back" onFold={onFold} trailing={headerTrailing}>
        <span className="flex-1" />
      </ColumnHeader>
      <div className="nx-session min-h-0 flex-1 overflow-y-auto">
        <section className="nx-session-sec">
          <h3 className="nx-session-title">{t("对话名称", "Conversation name")}</h3>
          {/* The live conversation's name, the one Past conversations lists
              it under once it is filed. Empty means the name its first
              question gave it, shown as the placeholder. */}
          <Field
            frameClassName="nx-session-field"
            aria-label={t("对话名称", "The conversation's name")}
            data-testid="session-name"
            value={name}
            maxLength={80}
            placeholder={session?.autoName || t("默认取自首个提问", "Named from its first question")}
            onChange={(event) => setName(event.target.value)}
            onBlur={() => {
              if (name.trim() !== (session?.name ?? "")) void change({ name });
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter") (event.target as HTMLInputElement).blur();
            }}
          />
          <p className="nx-session-hint">{t("与「历史对话」中显示的名称一致。", "The same name as in Past conversations.")}</p>
        </section>

        {session?.account?.remoteAvailable !== false ? (
          <section className="nx-session-sec">
            <h3 className="nx-session-title">
              <span id={remoteLabel}>{t("远程控制", "Remote control")}</span>
              <Switch
                className="ml-auto"
                checked={Boolean(remote?.enabled)}
                aria-labelledby={remoteLabel}
                data-testid="session-remote"
                onChange={(on) => void change({ remote: on })}
              />
            </h3>
            {remote?.enabled ? (
              <>
                <p className="nx-session-hint" data-testid="session-remote-state">
                  {remote.state === "connected" ? (
                    <>
                      {t("项目打开期间保持连接。在 claude.ai 上的名称为 ", "Connected while this project is open. On claude.ai as ")}
                      <span className="nx-session-remote-name" data-testid="session-remote-name">
                        {session?.sessionName ?? session?.folderName ?? ""}
                      </span>
                      {t("。", ".")}
                    </>
                  ) : remote.state === "failed"
                    ? t("CLI 未能开启远程控制，请关闭后再重新开启重试。", "The CLI did not open remote control. Turn it off and on to try again.")
                    : t("正在连接到 claude.ai。", "Connecting to claude.ai.")}
                  {remote.state === "connected" && remote.url ? (
                    <>
                      <br />
                      <ExternalLink href={remote.url}>{t("在 claude.ai 中打开", "Open it on claude.ai")}</ExternalLink>
                    </>
                  ) : null}
                </p>
                <p className="nx-session-hint mt-1">
                  {t(
                    "通过远程发送的提问会遵循项目权限模式但不弹出确认卡片，需要询问的操作会被自动拒绝。该设置保存在本机。",
                    "A turn sent this way follows the project's mode with no cards: what the mode would ask about is refused. Kept on this computer.",
                  )}
                </p>
              </>
            ) : (
              <p className="nx-session-hint">
                {t(
                  "已关闭。开启后，在本机打开此项目期间，可通过 claude.ai/code、Claude 应用或其他 Claude Code 会话访问此项目的助手。",
                  "Off. On, this project's agent can be reached from claude.ai/code, the Claude app and your other Claude Code sessions while the project is open here.",
                )}
              </p>
            )}
          </section>
        ) : null}

        <section className="nx-session-sec">
          <h3 className="nx-session-title">
            {t("上下文", "Context")}
            {context?.totalTokens != null && context?.maxTokens ? (
              <span className="t-micro ml-auto text-ink-3" data-testid="session-context-tokens">
                {t(
                  `${tokens(context.totalTokens)} / ${tokens(context.maxTokens)}`,
                  `${tokens(context.totalTokens)} of ${tokens(context.maxTokens)}`,
                )}
              </span>
            ) : null}
          </h3>
          <Meter
            size="lg"
            className="my-2"
            label={t("对话上下文占用比例", "How full the conversation is")}
            value={(context?.percentage ?? 0) / 100}
            mark={compactAt / 100}
            warnAt={0.5}
            testid="session-context-meter"
          />
          <div className="nx-session-line">
            <span>{t("自动摘要阈值", "Summarize at")}</span>
            <Stepper
              what={t("阈值", "point")}
              verbs={[t("更早", "Earlier"), t("更晚", "Later")]}
              value={compactAt}
              steps={COMPACT_STEPS}
              display={`${compactAt}%`}
              testid="session-compact"
              onChange={async (percent) => {
                try {
                  const answer = await api.setCompactPercent(percent);
                  const current = get().session;
                  if (current) set({ session: { ...current, compactPercent: answer.compactPercent } });
                } catch (error: any) {
                  setFailed(error.message);
                }
              }}
            />
          </div>
          <p className="nx-session-hint">
            {t(
              "对应进度条上的标记位置，触发时会在对话中提示。与设置中「本机安装」的对应选项同步。",
              "The mark on the meter. The conversation says when it happens. The same setting as This install's row in Settings.",
            )}
          </p>
        </section>

        {subscription ? (
          <section className="nx-session-sec" data-testid="session-limits">
            <h3 className="nx-session-title">{t("套餐额度", "Plan limits")}</h3>
            {session?.limits?.length ? (
              session.limits.map((entry) => {
                const limitLabel = limitName(entry.type, locale);
                const resetLabel = resetWords(entry.resetsAt, undefined, locale);
                return (
                  <div
                    key={entry.type}
                    className="nx-session-limit"
                    data-warn={entry.status === "allowed_warning" || entry.status === "rejected" ? "" : undefined}
                  >
                    <span>{limitLabel}</span>
                    <Meter
                      label={limitLabel}
                      value={entry.utilization ?? 0}
                      warnAt={entry.status === "allowed" ? 2 : 0}
                      className="nx-session-limit-meter"
                    />
                    <small>
                      {entry.utilization !== null
                        ? t(`已用 ${Math.round(entry.utilization * 100)}%`, `${Math.round(entry.utilization * 100)}% used`)
                        : t("使用中", "In use")}
                      {resetLabel ? t(`，${resetLabel}`, `, ${resetLabel}`) : ""}
                      {entry.status === "allowed_warning" ? t("；接近上限", "; close to the limit") : ""}
                      {entry.status === "rejected" ? t("；已达上限，需等待重置后继续", "; reached, so turns wait until it resets") : ""}
                    </small>
                  </div>
                );
              })
            ) : (
              <p className="nx-session-hint">{t("完成一轮对话后，CLI 会汇报额度使用情况。", "The CLI reports these once a turn has run.")}</p>
            )}
          </section>
        ) : null}

        {totals ? (
          <section className="nx-session-sec">
            <h3 className="nx-session-title">{t("本项目用量", "This project")}</h3>
            <p className="nx-session-usage" data-testid="session-usage">
              {locale === "zh-CN" ? (
                <>
                  共 <b>{totals.turns}</b> 轮，模型耗时 <b>{duration(totals.durationMs, locale)}</b>，输出{" "}
                  <b>{tokens(totals.outputTokens)}</b> tokens，缓存读取 <b>{tokens(totals.cacheReadTokens)}</b> tokens
                  {!subscription && totals.costUsd ? (
                    <>
                      ，费用 <b>${totals.costUsd.toFixed(totals.costUsd < 1 ? 3 : 2)}</b>
                    </>
                  ) : null}
                  。
                </>
              ) : (
                <>
                  <b>{totals.turns}</b> {totals.turns === 1 ? "turn" : "turns"}, <b>{duration(totals.durationMs, locale)}</b> of model time,{" "}
                  <b>{tokens(totals.outputTokens)}</b> tokens written and <b>{tokens(totals.cacheReadTokens)}</b> read back from the cache
                  {!subscription && totals.costUsd ? (
                    <>
                      , <b>${totals.costUsd.toFixed(totals.costUsd < 1 ? 3 : 2)}</b>
                    </>
                  ) : null}
                  .
                </>
              )}
            </p>
          </section>
        ) : null}

        <section className="nx-session-sec" data-testid="session-pages">
          <h3 className="nx-session-title">{t("已发布页面", "Pages")}</h3>
          {pages === null ? null : pages.length ? (
            pages.map((page) => (
              <Row
                key={page.name}
                className="nx-session-page"
                leading={<PageIcon size={14} />}
                data-testid="session-page"
                trailing={
                  <>
                    <Button variant="quiet" size="inline" onClick={() => projectId && window.open(api.pageUrlThemed(projectId, page.name), "_blank", "noopener,noreferrer")}>
                      {t("打开", "Open")}
                    </Button>
                    <Button variant="quiet" size="inline" onClick={() => projectId && copy(new URL(api.pageUrl(projectId, page.name), window.location.href).href, page.name)}>
                      {copied === page.name ? t("已复制", "Copied") : t("复制链接", "Copy link")}
                    </Button>
                    <Button
                      variant="danger"
                      size="inline"
                      data-testid="session-page-delete"
                      onClick={async () => {
                        if (!projectId) return;
                        await api.deletePage(projectId, page.name).catch(() => undefined);
                        setPages((was) => (was ?? []).filter((entry) => entry.name !== page.name));
                      }}
                    >
                      {t("删除", "Delete")}
                    </Button>
                  </>
                }
              >
                <span className="t-code-sm">{page.name}</span>
              </Row>
            ))
          ) : (
            <p className="nx-session-hint">
              {t(
                "尚未发布任何页面。让 Claude 生成页面后，页面会出现在这里并受当前登录保护。",
                "Nothing published yet. Ask Claude for a page and it appears here, behind this install's sign-in.",
              )}
            </p>
          )}
        </section>

        {session?.id ? (
          <section className="nx-session-sec">
            <h3 className="nx-session-title">{t("会话信息", "Session")}</h3>
            <Field
              className="nx-field-mono"
            frameClassName="nx-session-field"
              readOnly
              aria-label={t("会话 ID", "The session's id")}
              data-testid="session-id"
              value={session.id}
              trailing={
                <Button variant="quiet" size="inline" onClick={() => copy(session.id ?? "", "id")}>
                  {copied === "id" ? t("已复制", "Copied") : t("复制", "Copy")}
                </Button>
              }
            />
            <p className="nx-session-hint">
              {t(
                "如需在终端中继续此会话，请在项目目录中运行下方命令，并先关闭此处的项目窗口，避免两边同时响应。",
                "To carry it on in a terminal, run the command in the project's folder, with the project closed here so the two do not answer at once.",
              )}
            </p>
            <Button
              variant="ghost"
              size="inline"
              className="mt-2"
              data-testid="session-resume"
              onClick={() => copy(`claude --resume ${session.id}`, "resume")}
            >
              {copied === "resume" ? t("已复制", "Copied") : t("复制 claude --resume", "Copy claude --resume")}
            </Button>
          </section>
        ) : null}

        {failed ? <p className="nx-session-sec text-compact text-error">{failed}</p> : null}
      </div>
    </div>
  );
}
