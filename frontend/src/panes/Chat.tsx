import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import api, { type AgentWindow } from "../api";
import { usePick } from "../i18n";
import { useLatestRef, usePublishedHandle } from "../hooks/useStableHooks";
import { agentName, type Provider } from "../agent-name";
import type { TerminalPosition } from "../appearance";
import { readSession, writeSession } from "../remember";
import { set as setStore, useStore } from "../store";
import { Button, IconButton } from "../ui/Button";
import { CommentIcon, ContextIcon, ExternalLinkIcon, HostIcon, PanelBottomIcon, PanelRightIcon, UpdateIcon } from "../ui/icons";
import { AgentTabBar } from "./AgentTabBar";
import {
  labelForAgentWindow,
  MAX_AGENT_WINDOWS,
  nextActiveAfterClose,
} from "./agent-windows";
import { ColumnHeader } from "./column-header";
import type { HarnessTerminalHandle } from "./HarnessTerminal";
import type { DshWebFrameHandle } from "./DshWebFrame";
import type { Draft } from "./agent-gui/draft";
import type { Summary } from "./agent-gui/Conversations";

const ContextPanel = lazy(() => import("./ContextPanel"));
const HistorySheet = lazy(() => import("./agent-gui/HistorySheet"));
const HarnessGui = lazy(() => import("./agent-gui/HarnessGui"));
const HarnessTerminal = lazy(() => import("./HarnessTerminal"));
const DshWebFrame = lazy(() => import("./DshWebFrame"));

export type ChatHandle = {
  /** Seed the active composer or terminal without submitting. */
  seed(text: string): void;
  /** Open the project context view inside this pane without killing live agents. */
  showReads(kind?: "style" | "voice"): void;
  /** Focus the active agent surface. */
  focusComposer(): boolean;
  /** Re-fit the active xterm.js viewport after visibility or layout changes. */
  fitTerminal(): void;
  /** Add and activate a new agent window in this project. */
  addWindow(provider: Provider): Promise<void>;
  /** Replace one agent window's provider in place without affecting sibling windows. */
  replaceWindow(windowId: string, provider: Provider): Promise<void>;
};

type InteractiveHandle =
  Pick<HarnessTerminalHandle, "focus" | "write"> & Partial<Pick<HarnessTerminalHandle, "fit">>;

function usesGui(win: AgentWindow): boolean {
  return win.provider !== "dsh" && win.guiAvailable === true && win.surface !== "terminal";
}

function activeSessionKey(projectId: string): string {
  return `nexttex.agentActive.${projectId}`;
}

function makeLocalFallback(provider: Provider): AgentWindow[] {
  if (provider === "none") return [];
  return [
    {
      id: `local:${provider}`,
      provider,
      seq: 1,
      dshSlot: "",
      running: false,
      createdAt: Date.now(),
    },
  ];
}

/** Multi-window Coding Agent pane for the four external harnesses:
 *  - CodeX, Agy, Claude Code: a conversation or an optional terminal.
 *  - DSH: persistent sandboxed native DSH WebUI iframes (`DshWebFrame`).
 *
 *  Up to 4 windows stay mounted per project (inactive windows and ContextPanel
 *  toggles hide via CSS rather than unmounting) so tab switches are instant and
 *  background processes survive reloads and disconnects for up to 24 hours.
 */
export default function Chat({
  onFold,
  onChangeAgent,
  onAddAgent,
  onConfigureWindow,
  terminalPosition = "right",
  onTogglePosition,
  configNonce = 0,
  headerTrailing,
  onSurfaceReady,
  handleRef,
}: {
  onFold?: () => void;
  /** Legacy fallback opener for AgentSheet when no window-specific handler is supplied. */
  onChangeAgent?: () => void;
  /** Clicking `+` in `chat-header` opens AgentSheet in add mode. */
  onAddAgent?: () => void;
  /** Clicking the active card or right-click "Change or configure..." opens AgentSheet for that window. */
  onConfigureWindow?: (windowId: string, provider: Provider, windowCount: number) => void;
  /** Current dock layout (`right` column or VS Code-style `bottom` panel). */
  terminalPosition?: TerminalPosition;
  /** Quick header action to move the terminal between right and bottom (synced with Settings). */
  onTogglePosition?: () => void;
  /** Incremented ONLY when global Settings/default agent selection changes outside this pane. */
  configNonce?: number;
  /** Top-right theme/language controls mounted when this pane owns the top-right corner. */
  headerTrailing?: ReactNode;
  onSurfaceReady?: () => void;
  handleRef: (handle: ChatHandle | null) => void;
}) {
  const t = usePick();
  const tRef = useLatestRef(t);
  const agent = useStore((s) => s.agent);
  const projectId = useStore((s) => s.projectId);
  const projectRoot = useStore((s) => s.projectRoot);
  const resolvedProvider: Provider | null =
    agent?.provider === "codex" ||
    agent?.provider === "agy" ||
    agent?.provider === "claude" ||
    agent?.provider === "dsh" ||
    agent?.provider === "none"
      ? agent.provider
      : null;
  const fallbackProvider: Provider = resolvedProvider ?? "claude";

  const [windows, setWindows] = useState<AgentWindow[]>([]);
  const [maxWindows, setMaxWindows] = useState(MAX_AGENT_WINDOWS);
  const [loadedProject, setLoadedProject] = useState<string | null>(null);
  const [switching, setSwitching] = useState<string | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [windowNonces, setWindowNonces] = useState<Record<string, number>>({});
  const [historyProject, setHistoryProject] = useState<string | null>(null);
  const drafts = useRef(new Map<string, Draft>());
  const [summaries, setSummaries] = useState<Record<string, Summary>>({});
  const focusChat = useRef<string | null>(null);
  const [mutating, setMutating] = useState(false);
  const [view, setView] = useState<"agent" | "reads">("agent");
  const [readsFor, setReadsFor] = useState<"style" | "voice" | null>(null);

  const readsButton = useRef<HTMLButtonElement | null>(null);
  const interactiveRefs = useRef<Map<string, InteractiveHandle>>(new Map());
  const dshRefs = useRef<Map<string, DshWebFrameHandle>>(new Map());
  const windowsRef = useLatestRef(windows);
  const activeIdRef = useLatestRef(activeId);
  const projectIdRef = useLatestRef(projectId);

  const applyServerWindows = useCallback(
    (pid: string, next: AgentWindow[], maxCap?: number, preferId?: string | null) => {
      if (projectIdRef.current !== pid) return;
      for (const [id, draft] of drafts.current) {
        if (!next.some((win) => win.id === id && win.provider === draft.provider)) drafts.current.delete(id);
      }
      setWindows(next);
      if (typeof maxCap === "number" && maxCap > 0) setMaxWindows(maxCap);
      setActiveId((current) => {
        const candidate = preferId ?? current ?? readSession(activeSessionKey(pid));
        const chosen =
          candidate && next.some((w) => w.id === candidate)
            ? candidate
            : next[0]?.id ?? null;
        if (chosen) writeSession(activeSessionKey(pid), chosen);
        return chosen;
      });
    },
    [projectIdRef],
  );

  // A key rotation retires every process using those credentials. Keep
  // unaffected clients mounted, and reconnect stopped GUIs in place so
  // unsent drafts and attachments survive the new process.
  const resumeStopped = useCallback((next: AgentWindow[], provider?: Provider, retryId?: string) => {
    const stopped = next.filter((win) =>
      (win.id === retryId || (!win.running && (!provider || win.provider === provider)))
      && windowsRef.current.some((old) => old.id === win.id && old.provider === win.provider),
    );
    if (stopped.length) setWindowNonces((current) => {
      const revisions = { ...current };
      for (const win of stopped) revisions[win.id] = (current[win.id] ?? 0) + 1;
      return revisions;
    });
  }, [windowsRef]);

  // Sync open agent windows for the active project from the server.
  useEffect(() => {
    if (!projectId) {
      setWindows([]);
      setActiveId(null);
      setLoadedProject(null);
      return;
    }
    if (resolvedProvider === "none") {
      setWindows([]);
      setActiveId(null);
      setLoadedProject(projectId);
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const res = await api.agentWindows(projectId, true);
        if (cancelled) return;
        if (loadedProject === projectId) resumeStopped(res.windows);
        applyServerWindows(projectId, res.windows, res.maxWindows);
      } catch {
        if (cancelled || loadedProject === projectId) return;
        const fallback = makeLocalFallback(fallbackProvider);
        applyServerWindows(projectId, fallback, MAX_AGENT_WINDOWS);
      } finally {
        if (!cancelled) setLoadedProject(projectId);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [projectId, configNonce, resolvedProvider === "none", applyServerWindows, resumeStopped]);

  const windowsLoaded = loadedProject === projectId;
  const activeWindow = windowsLoaded
    ? windows.find((w) => w.id === activeId) ?? windows[0] ?? null
    : null;
  const activeWindowId = activeWindow?.id ?? null;
  const activeProvider: Provider = activeWindow?.provider ?? fallbackProvider;
  const activeName = agentName(activeProvider);
  const activeDisplayName = activeWindow
    ? labelForAgentWindow(activeWindow, windows)
    : activeName === "the agent"
      ? t("助手", activeName)
      : activeName;

  const selectWindow = useCallback(
    (windowId: string) => {
      setSwitching(null);
      setActiveId(windowId);
      if (projectIdRef.current) {
        writeSession(activeSessionKey(projectIdRef.current), windowId);
      }
      setView("agent");
    },
    [projectIdRef],
  );

  const configureWindow = useCallback(
    (windowId: string) => {
      const target = windowsRef.current.find((w) => w.id === windowId);
      if (onConfigureWindow && target) {
        onConfigureWindow(target.id, target.provider, windowsRef.current.length);
      } else {
        onChangeAgent?.();
      }
    },
    [onChangeAgent, onConfigureWindow, windowsRef],
  );

  const addWindow = useCallback(
    async (provider: Provider, focus = false, conversationId?: string) => {
      const pid = projectIdRef.current;
      if (!pid || provider === "none") return;
      setMutating(true);
      try {
        const res = await api.createAgentWindow(pid, provider, conversationId);
        if (projectIdRef.current !== pid) return;
        if (focus) focusChat.current = res.window.id;
        resumeStopped(res.windows, provider);
        applyServerWindows(pid, res.windows, res.maxWindows, res.window.id);
        setView("agent");
      } catch (err: unknown) {
        const msg = err instanceof Error && err.message ? err.message : tRef.current("无法启动新的写作助手。", "Could not start another agent.");
        setStore({ error: msg });
      } finally {
        setMutating(false);
      }
    },
    [applyServerWindows, projectIdRef, resumeStopped, tRef],
  );

  const replaceWindow = useCallback(
    async (windowId: string, provider: Provider, retry = false) => {
      const pid = projectIdRef.current;
      if (!pid || provider === "none") return;
      setMutating(true);
      try {
        const existing = windowsRef.current.find((win) => win.id === windowId);
        // PATCH always terminates the target. A settings confirmation for
        // the current provider only needs its updated auth and process state.
        // The default-provider change can also have reset the window list.
        const res = existing?.provider === provider && usesGui(existing)
          ? await api.agentWindows(pid, true)
          : await api.replaceAgentWindow(pid, windowId, provider).catch(() => api.agentWindows(pid, true));
        if (projectIdRef.current !== pid) return;
        resumeStopped(res.windows, provider, retry ? windowId : undefined);
        applyServerWindows(pid, res.windows, res.maxWindows, windowId);
        setView("agent");
      } catch (err: unknown) {
        const msg = err instanceof Error && err.message ? err.message : tRef.current("切换写作助手失败。", "Could not switch coding agent.");
        setStore({ error: msg });
      } finally {
        setMutating(false);
      }
    },
    [applyServerWindows, projectIdRef, resumeStopped, tRef, windowsRef],
  );

  const closeWindow = useCallback(
    async (windowId: string) => {
      const pid = projectIdRef.current;
      if (!pid || windowsRef.current.length <= 1) return;
      setMutating(true);
      try {
        const preferred = nextActiveAfterClose(windowsRef.current, activeIdRef.current, windowId);
        const res = await api.closeAgentWindow(pid, windowId);
        interactiveRefs.current.delete(windowId);
        dshRefs.current.delete(windowId);
        applyServerWindows(pid, res.windows, res.maxWindows, preferred);
      } catch (err: unknown) {
        const msg = err instanceof Error && err.message ? err.message : tRef.current("关闭写作助手失败。", "Could not close coding agent.");
        setStore({ error: msg });
      } finally {
        setMutating(false);
      }
    },
    [activeIdRef, applyServerWindows, projectIdRef, tRef, windowsRef],
  );

  const switchSurface = async (win: AgentWindow) => {
    if (!projectId || !win.guiAvailable || mutating) return;
    if (drafts.current.get(win.id)?.files.some((file) => !file.path && !file.error)) {
      setStore({ error: t("请等待附件上传完成。", "Wait for the attachments to finish uploading.") });
      return;
    }
    setMutating(true);
    try {
      const next = await api.setAgentSurface(projectId, win.id, usesGui(win) ? "terminal" : "gui");
      if (projectIdRef.current !== projectId) return;
      setWindows((old) => old.map((item) => item.id === win.id ? next : item));
      setSwitching(null);
    } catch (err) {
      setStore({ error: err instanceof Error ? err.message : t("无法切换界面。", "Could not switch views.") });
    } finally {
      setMutating(false);
    }
  };

  const reorderWindows = useCallback(
    (order: string[]) => {
      const pid = projectIdRef.current;
      if (!pid) return;
      const previous = windowsRef.current;
      const byId = new Map(previous.map((w) => [w.id, w]));
      const next = order.map((id) => byId.get(id)).filter((w): w is AgentWindow => Boolean(w));
      if (next.length !== previous.length) return;
      setWindows(next);
      void api.reorderAgentWindows(pid, order).catch(() => {
        setWindows(previous);
      });
    },
    [projectIdRef, windowsRef],
  );

  const focusSurface = useCallback(() => {
    const wid = activeIdRef.current ?? windowsRef.current[0]?.id ?? null;
    if (!wid) return false;
    const frame = dshRefs.current.get(wid);
    if (frame) return frame.focus();
    const input = interactiveRefs.current.get(wid);
    if (!input) return false;
    input.focus();
    return true;
  }, [activeIdRef, windowsRef]);

  // Context hides the live agent. Focus its input only after it is visible
  // and only in response to a command the writer explicitly sent.
  const focusOnReturn = useRef(false);
  // A hand-off can beat the window list or the lazy composer bundle. Save
  // its destination as well as its text, so it never crosses projects.
  const pendingSeed = useRef<{ project: string; window: string | null; text: string } | null>(null);
  useEffect(() => {
    pendingSeed.current = null;
    focusChat.current = null;
    setSwitching(null);
  }, [projectId]);
  useEffect(() => {
    if (activeWindowId && focusChat.current === activeWindowId) {
      focusChat.current = null;
      interactiveRefs.current.get(activeWindowId)?.focus();
    }
  }, [activeWindowId]);
  const seed = useCallback(
    (text: string) => {
      const target = loadedProject === projectId ? activeWindow : null;
      const handle = target && interactiveRefs.current.get(target.id);
      if (handle) handle.write(text);
      else if (projectId && target?.provider !== "dsh") {
        pendingSeed.current = { project: projectId, window: target?.id ?? null, text };
      }
      if (view === "agent") focusSurface();
      else {
        focusOnReturn.current = true;
        setView("agent");
      }
    },
    [activeWindow, focusSurface, loadedProject, projectId, view],
  );

  useLayoutEffect(() => {
    if (view === "agent" && focusOnReturn.current) {
      focusOnReturn.current = false;
      focusSurface();
    }
  }, [focusSurface, view]);

  usePublishedHandle(
    handleRef,
    () => ({
      showReads: (kind?: "style" | "voice") => {
        setView("reads");
        if (kind) setReadsFor(kind);
      },
      seed,
      focusComposer: focusSurface,
      fitTerminal: () => {
        const wid = activeIdRef.current ?? windowsRef.current[0]?.id ?? null;
        if (wid) interactiveRefs.current.get(wid)?.fit?.();
      },
      addWindow,
      replaceWindow,
    }),
    [activeIdRef, addWindow, focusSurface, replaceWindow, seed, windowsRef],
  );

  // Refit the active CLI terminal whenever visibility, active window, or dock layout changes.
  useEffect(() => {
    if (view === "agent" && activeWindow && activeWindow.provider !== "dsh") {
      interactiveRefs.current.get(activeWindow.id)?.fit?.();
    }
  }, [view, terminalPosition, activeWindow]);

  const isDshWeb = Boolean(projectId && activeWindow && activeWindow.provider === "dsh");
  const activeDshUrl =
    isDshWeb && projectId && activeWindow
      ? activeWindow.dshSlot
        ? `/api/projects/${encodeURIComponent(projectId)}/agent/dsh-web-slots/${encodeURIComponent(activeWindow.dshSlot)}/`
        : `/api/projects/${encodeURIComponent(projectId)}/agent/dsh-web/`
      : "";

  const switchable = activeWindow && activeWindow.provider !== "dsh" && !activeWindow.id.startsWith("local:");
  const showingGui = !!activeWindow && usesGui(activeWindow);
  const activity = activeWindowId ? summaries[activeWindowId]?.status : undefined;
  const finishFirst = showingGui && (activity === "waiting" || activity === "working");
  const chats = windows.filter(usesGui).map((win) => ({
    id: win.id, label: labelForAgentWindow(win, windows), summary: summaries[win.id],
  }));
  const surfaceAction = showingGui
    ? t("切换到终端", "Switch to terminal")
    : t("切换到对话界面", "Switch to chat");
  const isBottom = terminalPosition === "bottom";
  // A placeholder keeps the header stable. Configuring it before the
  // project window arrives would change the default agent instead.
  const headerWindows =
    windowsLoaded && windows.length > 0
      ? windows
      : resolvedProvider && resolvedProvider !== "none"
        ? makeLocalFallback(resolvedProvider)
        : [];

  return (
    <div
      className="flex h-full min-h-0 flex-col break-words bg-surface-2"
      data-testid="chat"
      data-terminal-position={terminalPosition}
    >
      {view === "agent" ? (
        <ColumnHeader
          testid="chat-header"
          leading={
            <AgentTabBar
              windows={headerWindows}
              activeId={activeWindowId ?? headerWindows[0]?.id ?? null}
              maxWindows={maxWindows}
              busy={mutating || !windowsLoaded}
              onSelect={selectWindow}
              onConfigure={configureWindow}
              onAdd={() => {
                if (onAddAgent) onAddAgent();
                else onChangeAgent?.();
              }}
              onClose={(wid) => void closeWindow(wid)}
              onReorder={reorderWindows}
            />
          }
          onFold={onFold}
          foldDirection={isBottom ? "down" : "right"}
          trailing={headerTrailing}
          onClick={(event) => {
            if (!onFold) return;
            if ((event.target as HTMLElement).closest("button, select, input, [data-agent-tab]")) {
              return;
            }
            onFold();
          }}
        >
          <span className="min-w-0 flex-1" />
          {isDshWeb && activeWindow ? (
            <>
              <IconButton
                label={t("重启 DSH WebUI", "Restart DSH WebUI")}
                title={t("重启当前 DSH WebUI 进程", "Restart the active DSH WebUI process")}
                data-testid="dsh-web-restart"
                onClick={() => dshRefs.current.get(activeWindow.id)?.restart()}
              >
                <UpdateIcon />
              </IconButton>
              <IconButton
                label={t("在新标签页打开 DSH WebUI", "Open DSH WebUI in new tab")}
                title={t("在独立浏览器标签页中打开 DSH 原生 WebUI", "Open native DSH WebUI in a new browser tab")}
                data-testid="dsh-web-open-tab"
                onClick={() => {
                  if (activeDshUrl) {
                    window.open(activeDshUrl, "_blank", "noopener,noreferrer");
                  }
                }}
              >
                <ExternalLinkIcon />
              </IconButton>
            </>
          ) : null}
          {switchable && activeWindow && (
            <IconButton
              data-testid="agent-surface"
              label={surfaceAction}
              on={switching === activeWindow.id}
              disabled={mutating}
              aria-expanded={switching === activeWindow.id}
              onClick={() => setSwitching((wid) => wid === activeWindow.id ? null : activeWindow.id)}
            >
              {showingGui ? <HostIcon /> : <CommentIcon />}
            </IconButton>
          )}
          <IconButton
            ref={readsButton}
            label={t(`${activeDisplayName} 的上下文`, `What ${activeName} reads`)}
            title={t("查看记忆、模板、写作风格与可复用提示词", "Memory, template, writing voice and reusable prompts")}
            data-testid="context-open"
            onClick={() => setView("reads")}
          >
            <ContextIcon />
          </IconButton>
          {onTogglePosition ? (
            <IconButton
              label={showingGui
                ? isBottom ? t("将助手移至右侧", "Move agent to right") : t("将助手移至下方", "Move agent to bottom")
                : isBottom ? t("将终端移至右侧", "Move terminal to right") : t("将终端移至下方", "Move terminal to bottom")}
              data-testid="terminal-position-toggle"
              onClick={onTogglePosition}
            >
              {isBottom ? <PanelRightIcon /> : <PanelBottomIcon />}
            </IconButton>
          ) : null}
        </ColumnHeader>
      ) : (
        <ColumnHeader
          title={t(`${activeDisplayName} 的上下文`, `What ${activeName} reads`)}
          onBack={() => {
            setView("agent");
            window.setTimeout(() => readsButton.current?.focus({ preventScroll: true }), 0);
          }}
          backTestid="reads-back"
          onFold={onFold}
          foldDirection={isBottom ? "down" : "right"}
          trailing={headerTrailing}
        />
      )}

      {projectId && historyProject === projectId && (
        <Suspense fallback={null}>
          <HistorySheet key={projectId} projectId={projectId} full={windows.length >= maxWindows}
            onClose={() => setHistoryProject(null)}
            onResume={(chat) => {
              setHistoryProject(null);
              setSwitching(null);
              if (chat.windowId && windows.some((win) => win.id === chat.windowId)) {
                focusChat.current = chat.windowId;
                selectWindow(chat.windowId);
              } else void addWindow(chat.provider, true, chat.id);
            }} />
        </Suspense>
      )}
      {view === "agent" && switchable && activeWindow && switching === activeWindow.id && (
        <div className="nx-confirm mx-2 max-h-1/2 shrink-0 overflow-auto" role="alert">
          <p>
            {activeWindow.guiAvailable
              ? finishFirst
                ? t("请先完成或停止当前任务，再切换到终端。", "Finish or stop the current task before switching to the terminal.")
                : showingGui
                  ? t("将在终端继续当前会话。未发送的草稿会保留在对话界面。", "Continue this conversation in the terminal. Your draft stays in chat.")
                  : t("将停止终端进程，并在对话界面继续当前会话。", "Stop the terminal process and continue this conversation in chat.")
              : activeWindow.guiReason === "api_key_required"
                ? t("对话界面需要 API Key。账号登录可继续使用原生终端。", "Chat requires an API key. Account sign-in is available in the native terminal.")
                : t("此配置暂不支持对话界面。", "Chat is unavailable with these settings.")}
          </p>
          <div className="nx-confirm-actions flex-wrap">
            <Button size="inline" onClick={() => setSwitching(null)}>{t("取消", "Cancel")}</Button>
            {activeWindow.guiAvailable ? (
              <Button size="inline" variant="ghost" data-testid="agent-surface-confirm" disabled={mutating || finishFirst}
                onClick={() => void switchSurface(activeWindow)}>{surfaceAction}</Button>
            ) : (
              <Button size="inline" variant="ghost" onClick={() => { setSwitching(null); configureWindow(activeWindow.id); }}>
                {t("配置助手", "Configure agent")}
              </Button>
            )}
          </div>
        </div>
      )}

      {view === "reads" ? (
        <Suspense fallback={null}>
          <ContextPanel
            openFor={readsFor}
            onHandled={() => setReadsFor(null)}
            provider={activeProvider}
            onSeedTerminal={
              activeWindow && activeWindow.provider !== "dsh"
                ? seed
                : undefined
            }
          />
        </Suspense>
      ) : null}

      {/* Keep every open agent surface (up to 4) mounted and toggle visibility
          with CSS so switching tabs or opening ContextPanel never restarts a
          live conversation, CLI PTY or DSH WebUI session. */}
      {loadedProject === projectId && projectId
        ? windows.map((win) => {
            const isActive = win.id === activeWindowId;
            const visible = view === "agent" && isActive;
            const winNonce = windowNonces[win.id] ?? 0;
            const label = labelForAgentWindow(win, windows);

            if (win.provider === "dsh") {
              return (
                <div
                  key={win.id}
                  className={visible ? "flex min-h-0 flex-1 flex-col" : "hidden"}
                  data-agent-window={win.id}
                  data-agent-provider="dsh"
                  data-active={isActive ? "true" : undefined}
                  data-testid={isActive ? "chat-dsh-host" : undefined}
                >
                  <Suspense
                    fallback={
                      <div className="p-3 t-meta text-ink-3">
                        {t("正在启动 DSH 原生 WebUI…", "Starting native DSH WebUI…")}
                      </div>
                    }
                  >
                    <DshWebFrame
                      key={`${projectId}:${win.id}:${win.dshSlot}:${winNonce}`}
                      projectId={projectId}
                      slotId={win.dshSlot}
                      testid={isActive ? "dsh-web-iframe" : `dsh-web-iframe-${win.id}`}
                      onConfigureAgent={() => configureWindow(win.id)}
                      handleRef={(h) => {
                        if (h) {
                          dshRefs.current.set(win.id, h);
                          if (visible && onSurfaceReady) queueMicrotask(onSurfaceReady);
                        } else dshRefs.current.delete(win.id);
                      }}
                    />
                  </Suspense>
                </div>
              );
            }

            const gui = usesGui(win);
            const isLocal = win.id.startsWith("local:");
            const endpoint = `/api/projects/${encodeURIComponent(projectId)}/agent/cli?provider=${encodeURIComponent(win.provider)}`;
            const key = `${projectId}:${win.id}:${win.provider}`;
            const publish = (handle: InteractiveHandle | null) => {
              if (!handle) {
                interactiveRefs.current.delete(win.id);
                return;
              }
              interactiveRefs.current.set(win.id, handle);
              // Let sibling effects publish their handles before the parent tries to focus.
              if (visible && onSurfaceReady) queueMicrotask(onSurfaceReady);
              const pending = pendingSeed.current;
              if (pending?.project === projectId && (pending.window ? pending.window === win.id : isActive)) {
                pendingSeed.current = null;
                handle.write(pending.text);
                if (visible) handle.focus();
              }
            };

            return (
              <div
                key={win.id}
                className={visible ? "flex min-h-0 min-w-0 flex-1 flex-col" : "hidden"}
                data-agent-window={win.id}
                data-agent-provider={win.provider}
                data-active={isActive ? "true" : undefined}
                data-testid={isActive ? gui ? "chat-gui-host" : "chat-cli-host" : undefined}
              >
                <Suspense
                  fallback={
                    <div className="p-3 t-meta text-ink-3">
                      {gui ? t("正在打开对话…", "Opening chat…") : t("正在启动 CLI 终端…", "Starting CLI terminal…")}
                    </div>
                  }
                >
                  {gui ? (
                    <HarnessGui
                      key={key}
                      projectId={projectId}
                      windowId={win.id}
                      label={label}
                      revision={winNonce}
                      navigation={{
                        windows: chats, current: win.id, limit: maxWindows,
                        full: windows.length >= maxWindows, mutating,
                        report: (summary) => setSummaries((previous) => {
                          const next = { ...previous };
                          if (summary) next[win.id] = summary;
                          else delete next[win.id];
                          return next;
                        }),
                        select: (id) => {
                          if (id === activeWindowId) interactiveRefs.current.get(id)?.focus();
                          else {
                            focusChat.current = id;
                            selectWindow(id);
                          }
                        },
                        draft: drafts.current.get(win.id),
                        remember: (draft) => drafts.current.set(win.id, { ...draft, provider: win.provider }),
                        history: () => setHistoryProject(projectId),
                        create: () => void addWindow(win.provider, true),
                        close: windows.length > 1 ? () => void closeWindow(win.id) : undefined,
                      }}
                      onReconnect={() => void replaceWindow(win.id, win.provider, true)}
                      onConfigure={() => configureWindow(win.id)}
                      handleRef={publish}
                    />
                  ) : (
                    <HarnessTerminal
                      key={`${key}:${winNonce}`}
                      fill
                      wsPath={isLocal ? endpoint : `${endpoint}&windowId=${encodeURIComponent(win.id)}`}
                      title={`${label} CLI`}
                      testid={isActive ? "chat-cli-terminal" : `chat-cli-terminal-${win.id}`}
                      projectId={projectId}
                      projectRoot={projectRoot || undefined}
                      onHistory={isLocal ? undefined : () => setHistoryProject(projectId)}
                      onBeforeRestart={isLocal ? undefined : () =>
                        api.restartAgentWindow(projectId, win.id).then(() => undefined)}
                      handleRef={publish}
                    />
                  )}
                </Suspense>
              </div>
            );
          })
        : null}
    </div>
  );
}
