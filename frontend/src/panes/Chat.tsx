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
import { IconButton } from "../ui/Button";
import { ContextIcon, ExternalLinkIcon, PanelBottomIcon, PanelRightIcon, UpdateIcon } from "../ui/icons";
import { AgentTabBar } from "./AgentTabBar";
import {
  labelForAgentWindow,
  MAX_AGENT_WINDOWS,
  nextActiveAfterClose,
} from "./agent-windows";
import { ColumnHeader } from "./column-header";
import type { HarnessTerminalHandle } from "./HarnessTerminal";
import type { DshWebFrameHandle } from "./DshWebFrame";

const ContextPanel = lazy(() => import("./ContextPanel"));
const HarnessTerminal = lazy(() => import("./HarnessTerminal"));
const DshWebFrame = lazy(() => import("./DshWebFrame"));

export type ChatHandle = {
  /** Pipe text into the active CLI terminal stdin without auto-submitting. */
  seed(text: string): void;
  /** Open the project context view inside this pane without killing live agents. */
  showReads(kind?: "style" | "voice"): void;
  /** Focus the active agent surface. */
  focusComposer(): void;
  /** Re-fit the active xterm.js viewport after visibility or layout changes. */
  fitTerminal(): void;
  /** Add and activate a new agent window in this project. */
  addWindow(provider: Provider): Promise<void>;
  /** Replace one agent window's provider in place without affecting sibling windows. */
  replaceWindow(windowId: string, provider: Provider): Promise<void>;
};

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
 *  - CodeX, Agy, Claude Code: persistent sandboxed CLI terminals (`HarnessTerminal`).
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
  const [windowsLoaded, setWindowsLoaded] = useState(false);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [windowNonces, setWindowNonces] = useState<Record<string, number>>({});
  const [mutating, setMutating] = useState(false);
  const [view, setView] = useState<"terminal" | "reads">("terminal");
  const [readsFor, setReadsFor] = useState<"style" | "voice" | null>(null);

  const readsButton = useRef<HTMLButtonElement | null>(null);
  const terminalRefs = useRef<Map<string, HarnessTerminalHandle>>(new Map());
  const dshRefs = useRef<Map<string, DshWebFrameHandle>>(new Map());
  const windowsRef = useLatestRef(windows);
  const activeIdRef = useLatestRef(activeId);
  const projectIdRef = useLatestRef(projectId);

  const applyServerWindows = useCallback(
    (pid: string, next: AgentWindow[], maxCap?: number, preferId?: string | null) => {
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
    [],
  );

  // Sync open agent windows for the active project from the server.
  useEffect(() => {
    if (!projectId) {
      setWindows([]);
      setActiveId(null);
      setWindowsLoaded(false);
      return;
    }
    if (resolvedProvider === "none") {
      setWindows([]);
      setActiveId(null);
      setWindowsLoaded(true);
      return;
    }
    let cancelled = false;
    setWindowsLoaded(false);
    void (async () => {
      try {
        const res = await api.agentWindows(projectId, true);
        if (cancelled) return;
        applyServerWindows(projectId, res.windows, res.maxWindows);
      } catch {
        if (cancelled) return;
        const fallback = makeLocalFallback(fallbackProvider);
        applyServerWindows(projectId, fallback, MAX_AGENT_WINDOWS);
      } finally {
        if (!cancelled) setWindowsLoaded(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [projectId, configNonce, resolvedProvider === "none", applyServerWindows]);

  const activeWindow =
    windows.find((w) => w.id === activeId) ?? windows[0] ?? null;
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
      setActiveId(windowId);
      if (projectIdRef.current) {
        writeSession(activeSessionKey(projectIdRef.current), windowId);
      }
      setView("terminal");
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
    async (provider: Provider) => {
      const pid = projectIdRef.current;
      if (!pid || provider === "none") return;
      setMutating(true);
      try {
        const res = await api.createAgentWindow(pid, provider);
        applyServerWindows(pid, res.windows, res.maxWindows, res.window.id);
        setView("terminal");
      } catch (err: unknown) {
        const msg = err instanceof Error && err.message ? err.message : tRef.current("无法启动新的写作助手。", "Could not start another agent.");
        setStore({ error: msg });
      } finally {
        setMutating(false);
      }
    },
    [applyServerWindows, projectIdRef, tRef],
  );

  const replaceWindow = useCallback(
    async (windowId: string, provider: Provider) => {
      const pid = projectIdRef.current;
      if (!pid || provider === "none") return;
      setMutating(true);
      try {
        const res = await api.replaceAgentWindow(pid, windowId, provider);
        applyServerWindows(pid, res.windows, res.maxWindows, res.window.id);
        setWindowNonces((prev) => ({ ...prev, [res.window.id]: (prev[res.window.id] ?? 0) + 1 }));
        setView("terminal");
      } catch {
        // In single-user mode, updating default selection may have already reset windows on server.
        try {
          const fresh = await api.agentWindows(pid, true);
          applyServerWindows(pid, fresh.windows, fresh.maxWindows);
          setView("terminal");
        } catch (err: unknown) {
          const msg = err instanceof Error && err.message ? err.message : tRef.current("切换写作助手失败。", "Could not switch coding agent.");
          setStore({ error: msg });
        }
      } finally {
        setMutating(false);
      }
    },
    [applyServerWindows, projectIdRef, tRef],
  );

  const closeWindow = useCallback(
    async (windowId: string) => {
      const pid = projectIdRef.current;
      if (!pid || windowsRef.current.length <= 1) return;
      setMutating(true);
      try {
        const preferred = nextActiveAfterClose(windowsRef.current, activeIdRef.current, windowId);
        const res = await api.closeAgentWindow(pid, windowId);
        terminalRefs.current.delete(windowId);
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
    if (!wid) return;
    const win = windowsRef.current.find((w) => w.id === wid);
    if (win?.provider === "dsh") {
      dshRefs.current.get(wid)?.focus();
    } else {
      terminalRefs.current.get(wid)?.focus();
    }
  }, [activeIdRef, windowsRef]);

  // Context hides the live xterm. Focus its input only after it is visible
  // and only in response to a command the writer explicitly sent.
  const focusOnReturn = useRef(false);
  const seed = useCallback(
    (text: string) => {
      const wid = activeIdRef.current ?? windowsRef.current[0]?.id ?? null;
      if (wid) terminalRefs.current.get(wid)?.write(text);
      if (view === "terminal") focusSurface();
      else {
        focusOnReturn.current = true;
        setView("terminal");
      }
    },
    [activeIdRef, focusSurface, view, windowsRef],
  );

  useLayoutEffect(() => {
    if (view === "terminal" && focusOnReturn.current) {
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
        if (wid) terminalRefs.current.get(wid)?.fit();
      },
      addWindow,
      replaceWindow,
    }),
    [activeIdRef, addWindow, focusSurface, replaceWindow, seed, windowsRef],
  );

  // Refit the active CLI terminal whenever visibility, active window, or dock layout changes.
  useEffect(() => {
    if (view === "terminal" && activeWindow && activeWindow.provider !== "dsh") {
      terminalRefs.current.get(activeWindow.id)?.fit();
    }
  }, [view, terminalPosition, activeWindow]);

  const isDshWeb = Boolean(projectId && activeWindow && activeWindow.provider === "dsh");
  const activeDshUrl =
    isDshWeb && projectId && activeWindow
      ? activeWindow.dshSlot
        ? `/api/projects/${encodeURIComponent(projectId)}/agent/dsh-web-slots/${encodeURIComponent(activeWindow.dshSlot)}/`
        : `/api/projects/${encodeURIComponent(projectId)}/agent/dsh-web/`
      : "";

  const isBottom = terminalPosition === "bottom";
  const headerWindows =
    windows.length > 0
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
      {view === "terminal" ? (
        <ColumnHeader
          testid="chat-header"
          leading={
            <AgentTabBar
              windows={headerWindows}
              activeId={activeWindowId ?? headerWindows[0]?.id ?? null}
              maxWindows={maxWindows}
              busy={mutating}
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
              label={isBottom ? t("将终端移至右侧", "Move terminal to right") : t("将终端移至下方", "Move terminal to bottom")}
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
            setView("terminal");
            window.setTimeout(() => readsButton.current?.focus({ preventScroll: true }), 0);
          }}
          backTestid="reads-back"
          onFold={onFold}
          foldDirection={isBottom ? "down" : "right"}
          trailing={headerTrailing}
        />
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
          live CLI PTY or DSH WebUI session. */}
      {windowsLoaded && projectId
        ? windows.map((win) => {
            const isActive = win.id === activeWindowId;
            const visible = view === "terminal" && isActive;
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
                        if (h) dshRefs.current.set(win.id, h);
                        else dshRefs.current.delete(win.id);
                      }}
                    />
                  </Suspense>
                </div>
              );
            }

            const isLocal = win.id.startsWith("local:");
            const wsPath = isLocal
              ? `/api/projects/${encodeURIComponent(projectId)}/agent/cli?provider=${encodeURIComponent(win.provider)}`
              : `/api/projects/${encodeURIComponent(projectId)}/agent/cli?provider=${encodeURIComponent(win.provider)}&windowId=${encodeURIComponent(win.id)}`;

            return (
              <div
                key={win.id}
                className={visible ? "flex min-h-0 flex-1 flex-col" : "hidden"}
                data-agent-window={win.id}
                data-agent-provider={win.provider}
                data-active={isActive ? "true" : undefined}
                data-testid={isActive ? "chat-cli-host" : undefined}
              >
                <Suspense
                  fallback={
                    <div className="p-3 t-meta text-ink-3">
                      {t("正在启动 CLI 终端…", "Starting CLI terminal…")}
                    </div>
                  }
                >
                  <HarnessTerminal
                    key={`${projectId}:${win.id}:${win.provider}:${winNonce}`}
                    fill
                    wsPath={wsPath}
                    title={`${label} CLI`}
                    testid={isActive ? "chat-cli-terminal" : `chat-cli-terminal-${win.id}`}
                    projectId={projectId}
                    projectRoot={projectRoot || undefined}
                    onBeforeRestart={
                      isLocal
                        ? undefined
                        : () =>
                            api.restartAgentWindow(projectId, win.id).then(() => undefined)
                    }
                    handleRef={(h) => {
                      if (h) terminalRefs.current.set(win.id, h);
                      else terminalRefs.current.delete(win.id);
                    }}
                  />
                </Suspense>
              </div>
            );
          })
        : null}
    </div>
  );
}
