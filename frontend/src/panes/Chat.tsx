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
import { usePick } from "../i18n";
import { agentName, type Provider } from "../agent-name";
import type { TerminalPosition } from "../appearance";
import { IconButton } from "../ui/Button";
import { ContextIcon, ExternalLinkIcon, PanelBottomIcon, PanelRightIcon, UpdateIcon } from "../ui/icons";
import { HarnessIcon } from "../ui/HarnessIcons";
import { ColumnHeader } from "./column-header";
import { useStore } from "../store";
import type { HarnessTerminalHandle } from "./HarnessTerminal";
import type { DshWebFrameHandle } from "./DshWebFrame";

const ContextPanel = lazy(() => import("./ContextPanel"));
const HarnessTerminal = lazy(() => import("./HarnessTerminal"));
const DshWebFrame = lazy(() => import("./DshWebFrame"));

export type ChatHandle = {
  /** Pipe text into the active CLI terminal stdin without auto-submitting. */
  seed(text: string): void;
  /** Open the project context view inside this pane without killing the CLI. */
  showReads(kind?: "style" | "voice"): void;
  /** Focus the live CLI terminal. */
  focusComposer(): void;
  /** Re-fit the xterm.js viewport (e.g. after unfolding or switching dock). */
  fitTerminal(): void;
};

/** Coding Agent pane for the four external harnesses:
 *  - CodeX, Agy, Claude Code: sandboxed interactive CLI terminals (`HarnessTerminal`).
 *  - DSH: sandboxed native DSH WebUI embedded via same-origin proxy (`DshWebFrame`).
 *
 *  Switching into ContextPanel hides the active agent surface with CSS rather
 *  than unmounting it so live sessions never restart.
 */
export default function Chat({
  onFold,
  onChangeAgent,
  terminalPosition = "right",
  onTogglePosition,
  configNonce = 0,
  headerTrailing,
  handleRef,
}: {
  onFold?: () => void;
  /** Clicking the header's harness name opens AgentSheet to switch or configure it. */
  onChangeAgent?: () => void;
  /** Current dock layout (`right` column or VS Code-style `bottom` panel). */
  terminalPosition?: TerminalPosition;
  /** Quick header action to move the terminal between right and bottom (synced with Settings). */
  onTogglePosition?: () => void;
  /** Incremented ONLY when the user saves updated credentials/selection in AgentSheet. */
  configNonce?: number;
  /** Top-right theme/language controls mounted when this pane owns the top-right corner. */
  headerTrailing?: ReactNode;
  handleRef: (handle: ChatHandle) => void;
}) {
  const t = usePick();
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
  const provider: Provider = resolvedProvider ?? "claude";
  const name = agentName(provider);
  const displayName = name === "the agent" ? t("助手", name) : name;

  const [view, setView] = useState<"terminal" | "reads">("terminal");
  const [readsFor, setReadsFor] = useState<"style" | "voice" | null>(null);
  const readsButton = useRef<HTMLButtonElement | null>(null);
  const terminalRef = useRef<HarnessTerminalHandle | null>(null);
  const dshWebRef = useRef<DshWebFrameHandle | null>(null);

  // Context hides the live xterm. Focus its input only after it is visible
  // and only in response to a command the writer explicitly sent.
  const focusOnReturn = useRef(false);
  const seed = useCallback((text: string) => {
    terminalRef.current?.write(text);
    if (view === "terminal") terminalRef.current?.focus();
    else {
      focusOnReturn.current = true;
      setView("terminal");
    }
  }, [view]);
  useLayoutEffect(() => {
    if (view === "terminal" && focusOnReturn.current) {
      focusOnReturn.current = false;
      terminalRef.current?.focus();
    }
  }, [view]);

  useEffect(() => {
    handleRef({
      showReads: (kind?: "style" | "voice") => {
        setView("reads");
        if (kind) setReadsFor(kind);
      },
      seed,
      focusComposer: () => {
        if (resolvedProvider === "dsh") {
          dshWebRef.current?.focus();
        } else {
          terminalRef.current?.focus();
        }
      },
      fitTerminal: () => {
        terminalRef.current?.fit();
      },
    });
  }, [handleRef, resolvedProvider, seed]);

  // Refit terminal cleanly when returning from ContextPanel or changing dock position.
  useEffect(() => {
    if (view === "terminal" && resolvedProvider !== "dsh") {
      const id = window.requestAnimationFrame(() => terminalRef.current?.fit());
      return () => window.cancelAnimationFrame(id);
    }
  }, [view, terminalPosition, resolvedProvider]);

  const isDshWeb = Boolean(projectId && resolvedProvider === "dsh");
  const dshWebUrl = isDshWeb
    ? `/api/projects/${encodeURIComponent(projectId!)}/agent/dsh-web/`
    : "";
  const wsPath =
    projectId && resolvedProvider && resolvedProvider !== "none" && resolvedProvider !== "dsh"
      ? `/api/projects/${encodeURIComponent(projectId)}/agent/cli?provider=${encodeURIComponent(resolvedProvider)}`
      : "";

  const isBottom = terminalPosition === "bottom";

  return (
    <div
      className="flex h-full min-h-0 flex-col break-words bg-surface-2"
      data-testid="chat"
      data-terminal-position={terminalPosition}
    >
      {view === "terminal" ? (
        <ColumnHeader
          title={displayName}
          titleIcon={<HarnessIcon provider={provider} size={15} />}
          testid="chat-header"
          onTitle={onChangeAgent}
          titleLabel={t(`当前协作助手：${displayName}。点击切换或配置。`, `Writing with ${name}. Click to change.`)}
          onFold={onFold}
          foldDirection={isBottom ? "down" : "right"}
          trailing={headerTrailing}
          onClick={(event) => {
            if (!onFold) return;
            if ((event.target as HTMLElement).closest("button, select, input")) return;
            onFold();
          }}
        >
          <span className="min-w-0 flex-1" />
          {isDshWeb ? (
            <>
              <IconButton
                label={t("重启 DSH WebUI", "Restart DSH WebUI")}
                title={t("重启当前项目的 DSH WebUI 进程", "Restart the DSH WebUI process for this project")}
                data-testid="dsh-web-restart"
                onClick={() => dshWebRef.current?.restart()}
              >
                <UpdateIcon />
              </IconButton>
              <IconButton
                label={t("在新标签页打开 DSH WebUI", "Open DSH WebUI in new tab")}
                title={t("在独立浏览器标签页中打开 DSH 原生 WebUI", "Open native DSH WebUI in a new browser tab")}
                data-testid="dsh-web-open-tab"
                onClick={() => {
                  if (dshWebUrl) {
                    window.open(dshWebUrl, "_blank", "noopener,noreferrer");
                  }
                }}
              >
                <ExternalLinkIcon />
              </IconButton>
            </>
          ) : null}
          <IconButton
            ref={readsButton}
            label={t(`${displayName} 的上下文`, `What ${name} reads`)}
            title={t("查看记忆、模板、写作风格与可复用提示词", "Memory, template, writing voice and reusable prompts")}
            data-testid="context-open"
            onClick={() => setView("reads")}
          >
            <ContextIcon />
          </IconButton>
          {onTogglePosition ? (
            <IconButton
              label={isBottom ? t("将终端移至右侧", "Move terminal to right") : t("将终端移至下方", "Move terminal to bottom")}
              title={isBottom ? t("切换为右侧终端布局", "Dock terminal on the right") : t("切换为下方终端布局（类 VS Code）", "Dock terminal at the bottom (VS Code-style)")}
              data-testid="terminal-position-toggle"
              onClick={onTogglePosition}
            >
              {isBottom ? <PanelRightIcon /> : <PanelBottomIcon />}
            </IconButton>
          ) : null}
        </ColumnHeader>
      ) : (
        <ColumnHeader
          title={t(`${displayName} 的上下文`, `What ${name} reads`)}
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
            provider={provider}
            onSeedTerminal={
              resolvedProvider && resolvedProvider !== "dsh" && resolvedProvider !== "none"
                ? seed
                : undefined
            }
          />
        </Suspense>
      ) : null}

      {/* Keep the active harness surface mounted even while ContextPanel is open
          so switching back never restarts the running CLI PTY or DSH WebUI. */}
      {isDshWeb && projectId ? (
        <div
          className={view === "terminal" ? "flex min-h-0 flex-1 flex-col" : "hidden"}
          data-testid="chat-dsh-host"
        >
          <Suspense
            fallback={
              <div className="p-3 t-meta text-ink-3">{t("正在启动 DSH 原生 WebUI…", "Starting native DSH WebUI…")}</div>
            }
          >
            <DshWebFrame
              key={`${projectId}:dsh:${configNonce}`}
              projectId={projectId}
              onConfigureAgent={onChangeAgent}
              handleRef={(h) => {
                dshWebRef.current = h;
              }}
            />
          </Suspense>
        </div>
      ) : wsPath ? (
        <div
          className={view === "terminal" ? "flex min-h-0 flex-1 flex-col" : "hidden"}
          data-testid="chat-cli-host"
        >
          <Suspense
            fallback={
              <div className="p-3 t-meta text-ink-3">{t("正在启动 CLI 终端…", "Starting CLI terminal…")}</div>
            }
          >
            <HarnessTerminal
              key={`${projectId}:${provider}:${configNonce}`}
              fill
              wsPath={wsPath}
              title={`${displayName} CLI`}
              testid="chat-cli-terminal"
              projectId={projectId || undefined}
              projectRoot={projectRoot || undefined}
              handleRef={(h) => {
                terminalRef.current = h;
              }}
            />
          </Suspense>
        </div>
      ) : null}
    </div>
  );
}
