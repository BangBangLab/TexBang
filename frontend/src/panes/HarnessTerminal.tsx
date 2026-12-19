import { useCallback, useEffect, useRef, useState } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import { WebLinksAddon } from "@xterm/addon-web-links";
import "@xterm/xterm/css/xterm.css";
import api from "../api";
import { actionFor } from "../actions";
import { APPEARANCE_CHANGED } from "../appearance";
import { absolutePath } from "../copy-path";
import { useLatestRef } from "../hooks/useStableHooks";
import { usePick } from "../i18n";
import { onFrame } from "../timing";
import { Button, IconButton } from "../ui/Button";
import { CloseIcon, HistoryIcon } from "../ui/icons";
import { ExternalLink } from "../ui/controls";
import {
  classifyTerminalPasteShortcut,
  copyToClipboardPreservingFocus,
  extractImageFiles,
  formatPastedImagePath,
  isMacPlatform,
  isTerminalCopyShortcut,
  parseOsc52,
  readClipboardPayload,
} from "./terminal-clipboard";

export type TerminalExitPayload = {
  code: number | null;
  status?: {
    installed?: boolean;
    loggedIn?: boolean;
    accountLabel?: string;
    email?: string;
  };
};

export type HarnessTerminalHandle = {
  /** Write raw UTF-8 text into the running PTY stdin (without auto-pressing Enter). */
  write(text: string): void;
  /** Move keyboard focus into xterm.js without scrolling the outer shell. */
  focus(): void;
  /** Trigger a fit & PTY resize sync (e.g. after unhiding or changing dock orientation). */
  fit(): void;
  /** Manually restart the underlying PTY WebSocket session. */
  restart(): void;
};

type HarnessTerminalProps = {
  /** API WebSocket path starting with `/api/...` (query string optional). */
  wsPath: string;
  /** Compact title shown in the terminal bar (e.g. `CodeX CLI`). */
  title: string;
  /** Fill the available space in the workspace or login sheet. */
  fill?: boolean;
  /** Focus an explicitly opened login terminal when it mounts. */
  autoFocus?: boolean;
  /** Optional test id on the outer frame. */
  testid?: string;
  /** Active project id, enabling pasted/dropped image uploads into `.nexttex/attachments/`. */
  projectId?: string;
  /** Resolved project root path (fallback if attachment response omits `absPath`). */
  projectRoot?: string;
  /** Called when the remote process finishes (e.g. login CLI completes). */
  onExit?: (payload: TerminalExitPayload) => void;
  /** Return from the login terminal to the harness chooser. */
  onClose?: () => void;
  /** Open saved conversations for this project without interrupting the PTY. */
  onHistory?: () => void;
  /** Optional hook run before reconnecting on an explicit Restart button press. */
  onBeforeRestart?: () => Promise<void> | void;
  /** Optional imperative handle ref for focusing or piping prompts into stdin. */
  handleRef?: (handle: HarnessTerminalHandle | null) => void;
};

const TERM_THEME = {
  background: "#1b1b1b",
  foreground: "#f0f0f0",
  cursor: "#de9a84",
  cursorAccent: "#1b1b1b",
  selectionBackground: "#383838",
  black: "#262626",
  red: "#e06c75",
  green: "#8cc265",
  yellow: "#e5c07b",
  blue: "#6fa8dc",
  magenta: "#c678dd",
  cyan: "#56b6c2",
  white: "#dcdfe4",
  brightBlack: "#6c7387",
  brightRed: "#f28b92",
  brightGreen: "#a7d982",
  brightYellow: "#f0d399",
  brightBlue: "#8ec0ec",
  brightMagenta: "#d89be8",
  brightCyan: "#79ccd6",
  brightWhite: "#f8f6f0",
};

function buildWsUrl(wsPath: string, cols: number, rows: number): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const sep = wsPath.includes("?") ? "&" : "?";
  return `${proto}//${window.location.host}${wsPath}${sep}cols=${cols}&rows=${rows}`;
}

/** Lazy-loaded interactive xterm.js terminal bound to a sandboxed server PTY WebSocket.
 *
 *  The WebSocket lifecycle depends strictly on `(wsPath, sessionEpoch)` so pane
 *  resizes, parent re-renders, dock orientation switches, and locale changes
 *  never tear down or restart an active terminal session.
 */
export default function HarnessTerminal({
  wsPath,
  title,
  fill = false,
  autoFocus = false,
  testid = "harness-terminal",
  projectId,
  projectRoot,
  onExit,
  onClose,
  onHistory,
  onBeforeRestart,
  handleRef,
}: HarnessTerminalProps) {
  const t = usePick();
  const tRef = useLatestRef(t);
  const projectIdRef = useLatestRef(projectId);
  const projectRootRef = useLatestRef(projectRoot);
  const hostRef = useRef<HTMLDivElement | null>(null);
  const onExitRef = useLatestRef(onExit);
  const onBeforeRestartRef = useLatestRef(onBeforeRestart);
  const restartingRef = useRef(false);
  const termRef = useRef<Terminal | null>(null);
  const publish = useLatestRef(handleRef);
  const fitRef = useRef<(() => void) | null>(null);
  const noticeTimerRef = useRef<number | null>(null);
  const dismissedUrlsRef = useRef<Set<string>>(new Set());

  const [state, setState] = useState<"connecting" | "live" | "exited" | "error">("connecting");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [urls, setUrls] = useState<string[]>([]);
  const [sessionEpoch, setSessionEpoch] = useState(0);
  const [clipNotice, setClipNotice] = useState<{ text: string; tone: "ok" | "busy" | "error" } | null>(null);
  const [pendingCopy, setPendingCopy] = useState<string | null>(null);

  const showClipNotice = useCallback((text: string, tone: "ok" | "busy" | "error", durationMs = 2200) => {
    if (noticeTimerRef.current !== null) {
      window.clearTimeout(noticeTimerRef.current);
      noticeTimerRef.current = null;
    }
    setClipNotice({ text, tone });
    if (durationMs > 0) {
      noticeTimerRef.current = window.setTimeout(() => {
        noticeTimerRef.current = null;
        setClipNotice(null);
      }, durationMs);
    }
  }, []);

  const showClipNoticeRef = useLatestRef(showClipNotice);

  const restart = useCallback(() => {
    if (restartingRef.current) return;
    dismissedUrlsRef.current.clear();
    setErrorMsg(null);
    setUrls([]);
    setPendingCopy(null);
    setClipNotice(null);
    setState("connecting");
    const before = onBeforeRestartRef.current;
    if (!before) {
      setSessionEpoch((n) => n + 1);
      return;
    }
    restartingRef.current = true;
    void Promise.resolve(before())
      .catch(() => undefined)
      .finally(() => {
        restartingRef.current = false;
        setSessionEpoch((n) => n + 1);
      });
  }, []);

  const dismissUrl = useCallback((link: string) => {
    dismissedUrlsRef.current.add(link);
    setUrls((prev) => prev.filter((item) => item !== link));
    termRef.current?.focus();
  }, []);

  const copyPendingNow = useCallback(async () => {
    if (!pendingCopy) return;
    const ok = await copyToClipboardPreservingFocus(pendingCopy, () => termRef.current?.focus());
    if (ok) {
      setPendingCopy(null);
      showClipNotice(tRef.current("已复制", "Copied"), "ok");
    } else {
      showClipNotice(tRef.current("浏览器拒绝访问剪贴板", "Clipboard blocked by browser"), "error", 3000);
    }
  }, [pendingCopy, showClipNotice]);

  useEffect(() => {
    return () => {
      if (noticeTimerRef.current !== null) {
        window.clearTimeout(noticeTimerRef.current);
        noticeTimerRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    const term = termRef.current;
    if (term) {
      term.options.fontSize = fill ? 13 : 12;
      fitRef.current?.();
    }
  }, [fill]);

  useEffect(() => {
    const container = hostRef.current;
    if (!container) return;

    // Switching harness or project target resets transient UI from the prior session.
    dismissedUrlsRef.current.clear();
    setState("connecting");
    setErrorMsg(null);
    setUrls([]);
    setPendingCopy(null);
    setClipNotice(null);

    let disposed = false;
    let lastCols = 0;
    let lastRows = 0;
    const encoder = new TextEncoder();

    // xterm measures cells on an offscreen canvas. A CSS var() there falls
    // back to the browser's default font and gives different grids by locale.
    const resolveMonoFamily = () =>
      getComputedStyle(container).getPropertyValue("--font-mono").trim() ||
      "'Source Code Pro', ui-monospace, monospace";
    const term = new Terminal({
      cursorBlink: true,
      convertEol: false,
      fontFamily: resolveMonoFamily(),
      fontSize: fill ? 13 : 12,
      lineHeight: 1.1,
      scrollback: 3000,
      theme: TERM_THEME,
    });
    const fitAddon = new FitAddon();
    const linksAddon = new WebLinksAddon((_event, uri) => {
      window.open(uri, "_blank", "noopener,noreferrer");
    });
    term.loadAddon(fitAddon);
    term.loadAddon(linksAddon);
    term.open(container);
    termRef.current = term;

    const refreshCellMetrics = () => {
      try {
        const nextFamily = resolveMonoFamily();
        if (term.options.fontFamily !== nextFamily) {
          term.options.fontFamily = nextFamily;
        }
        term.clearTextureAtlas?.();
        const core = (
          term as unknown as {
            _core?: { _charSizeService?: { measure?: () => void } };
          }
        )._core;
        core?._charSizeService?.measure?.();
      } catch {
        // Ignore measurement errors on detached or mocked terminals.
      }
    };

    const measureAndFit = (remeasure = false) => {
      if (disposed) return false;
      // Ignore 0x0 measurements while the pane is hidden/folded so xterm keeps
      // its sane dimensions instead of collapsing to 2x1.
      if (container.clientWidth < 40 || container.clientHeight < 24) return false;
      try {
        if (remeasure) refreshCellMetrics();
        fitAddon.fit();
        return true;
      } catch {
        return false;
      }
    };

    measureAndFit();
    const initCols = Math.max(20, term.cols || 80);
    const initRows = Math.max(10, term.rows || 24);
    lastCols = initCols;
    lastRows = initRows;

    const ws = new WebSocket(buildWsUrl(wsPath, initCols, initRows));
    ws.binaryType = "arraybuffer";

    // Chat can hand off a prompt as soon as it receives the handle. Only
    // these explicit writes wait for this socket, never keyboard input or
    // keystrokes from an earlier project or a restarted terminal.
    const seeds: string[] = [];
    const write = (text: string) => {
      if (disposed || restartingRef.current || !text) return;
      if (ws.readyState === WebSocket.CONNECTING) seeds.push(text);
      else if (ws.readyState === WebSocket.OPEN) ws.send(encoder.encode(text));
    };

    const sendResize = (remeasure = false) => {
      if (disposed) return;
      if (!measureAndFit(remeasure)) return;
      if (ws.readyState !== WebSocket.OPEN) return;
      const nextCols = Math.max(20, term.cols || initCols);
      const nextRows = Math.max(6, term.rows || initRows);
      if (nextCols === lastCols && nextRows === lastRows) return;
      lastCols = nextCols;
      lastRows = nextRows;
      ws.send(JSON.stringify({ type: "resize", cols: nextCols, rows: nextRows }));
    };

    let pendingRemeasure = false;
    const scheduleResize = onFrame(() => {
      const remeasure = pendingRemeasure;
      pendingRemeasure = false;
      sendResize(remeasure);
    });
    const scheduleRemeasure = () => {
      pendingRemeasure = true;
      scheduleResize();
    };
    fitRef.current = scheduleResize;

    ws.onopen = () => {
      if (disposed) return;
      setState("live");
      setErrorMsg(null);
      sendResize();
      for (const text of seeds.splice(0)) write(text);
      // A late connection must leave focus with the writer. Clicks and
      // explicit terminal commands already focus the terminal themselves.
    };

    ws.onmessage = (event) => {
      if (disposed) return;
      if (event.data instanceof ArrayBuffer) {
        term.write(new Uint8Array(event.data));
        return;
      }
      if (typeof event.data === "string") {
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === "url" && typeof msg.url === "string") {
            if (!dismissedUrlsRef.current.has(msg.url)) {
              setUrls((prev) => (prev.includes(msg.url) ? prev : [...prev, msg.url]));
            }
            return;
          }
          if (msg.type === "error") {
            setErrorMsg(String(msg.message || tRef.current("终端连接失败。", "Terminal error.")));
            setState("error");
            return;
          }
          if (msg.type === "exit") {
            setState("exited");
            onExitRef.current?.({
              code: typeof msg.code === "number" ? msg.code : null,
              status: msg.status,
            });
            return;
          }
        } catch {
          term.write(event.data);
        }
      }
    };

    ws.onerror = () => {
      if (disposed) return;
      setState((cur) => (cur === "exited" ? cur : "error"));
      setErrorMsg((cur) => cur || tRef.current("终端连接异常。", "Terminal connection error."));
    };

    ws.onclose = () => {
      if (disposed) return;
      seeds.length = 0;
      setState((cur) => (cur === "error" ? cur : "exited"));
    };

    const dataSub = term.onData((data) => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(encoder.encode(data));
      }
    });

    const isMac = isMacPlatform();
    let pasteFallbackTimer: number | null = null;
    let pasteGen = 0;
    let lastFallbackPaste: { at: number; kind: "text" | "image"; text: string } | null = null;

    const performCopy = async (text: string) => {
      if (disposed || !text) return;
      const ok = await copyToClipboardPreservingFocus(text, () => {
        if (!disposed) term.focus();
      });
      if (disposed) return;
      if (ok) {
        setPendingCopy(null);
        showClipNoticeRef.current(tRef.current("已复制", "Copied"), "ok");
      } else {
        // Browser policy blocked async clipboard write (e.g. strict gesture expiry):
        // keep the payload ready behind a one-click Copy button in the terminal bar.
        setPendingCopy(text);
        showClipNoticeRef.current(tRef.current("点击右侧按钮复制", "Click Copy to copy"), "busy", 0);
      }
    };

    const pasteImages = async (files: File[]) => {
      if (disposed || files.length === 0) return;
      const pid = projectIdRef.current;
      if (!pid) {
        showClipNoticeRef.current(
          tRef.current("仅项目终端支持粘贴图片", "Image paste is only available in project terminals"),
          "error",
          3000,
        );
        return;
      }
      showClipNoticeRef.current(
        files.length > 1
          ? tRef.current(`正在上传 ${files.length} 张图片…`, `Uploading ${files.length} images…`)
          : tRef.current("正在上传图片…", "Uploading image…"),
        "busy",
        0,
      );
      try {
        for (let i = 0; i < files.length; i += 1) {
          if (disposed) return;
          const uploaded = await api.attach(pid, files[i]);
          if (disposed) return;
          const targetPath =
            uploaded.absPath || absolutePath(projectRootRef.current || "", uploaded.path);
          const formatted = formatPastedImagePath(targetPath);
          if (i > 0) {
            await new Promise((resolve) => window.setTimeout(resolve, 80));
            if (disposed) return;
          }
          term.paste(i > 0 ? ` ${formatted}` : formatted);
        }
        if (!disposed) {
          term.focus();
          showClipNoticeRef.current(
            files.length > 1
              ? tRef.current(`已粘贴 ${files.length} 张图片`, `Attached ${files.length} images`)
              : tRef.current("已粘贴图片", "Image attached"),
            "ok",
          );
        }
      } catch (err: unknown) {
        if (disposed) return;
        const detail = err instanceof Error && err.message ? err.message : "";
        showClipNoticeRef.current(
          detail
            ? tRef.current(`图片上传失败：${detail}`, `Image upload failed: ${detail}`)
            : tRef.current("图片上传失败", "Image upload failed"),
          "error",
          4000,
        );
      }
    };

    const pasteFromClipboardApi = async () => {
      if (disposed) return;
      const gen = pasteGen;
      const { images, text } = await readClipboardPayload();
      if (disposed || pasteGen !== gen) return;
      if (images.length > 0) {
        lastFallbackPaste = { at: Date.now(), kind: "image", text: "" };
        await pasteImages(images);
        return;
      }
      if (text) {
        lastFallbackPaste = { at: Date.now(), kind: "text", text };
        term.paste(text);
        term.focus();
      }
    };

    const osc52Sub = term.parser?.registerOscHandler?.(52, (data) => {
      const decoded = parseOsc52(data);
      if (decoded !== null) {
        void performCopy(decoded);
      }
      return true;
    });

    term.attachCustomKeyEventHandler?.((ev) => {
      // Leave the panel shortcut to the workspace, including on the second press.
      if (actionFor(ev)?.id === "agent") return false;
      const hasSel = typeof term.hasSelection === "function" && term.hasSelection();
      if (isTerminalCopyShortcut(ev, hasSel, isMac)) {
        if (ev.type === "keydown") {
          const selected = typeof term.getSelection === "function" ? term.getSelection() : "";
          if (selected) {
            ev.preventDefault();
            void performCopy(selected);
          }
        }
        return false;
      }

      const pasteMode = classifyTerminalPasteShortcut(ev, isMac);
      if (pasteMode !== "none") {
        if (ev.type === "keydown") {
          if (pasteMode === "clipboard-api") {
            ev.preventDefault();
            void pasteFromClipboardApi();
          } else if (pasteMode === "native-with-fallback") {
            if (pasteFallbackTimer !== null) window.clearTimeout(pasteFallbackTimer);
            pasteFallbackTimer = window.setTimeout(() => {
              pasteFallbackTimer = null;
              void pasteFromClipboardApi();
            }, 100);
          }
        }
        // Returning `false` stops xterm.js from sending raw `0x16` (`^V`) into
        // the headless PTY, preventing X11 clipboard errors in CodeX/Claude/Agy.
        return false;
      }
      return true;
    });

    const onPaste = (event: ClipboardEvent) => {
      pasteGen += 1;
      if (pasteFallbackTimer !== null) {
        window.clearTimeout(pasteFallbackTimer);
        pasteFallbackTimer = null;
      }
      const cd = event.clipboardData;
      if (!cd) return;
      const images = extractImageFiles(cd);
      if (images.length > 0) {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (lastFallbackPaste && lastFallbackPaste.kind === "image" && Date.now() - lastFallbackPaste.at < 400) {
          lastFallbackPaste = null;
          return;
        }
        lastFallbackPaste = null;
        void pasteImages(images);
        return;
      }
      const text = cd.getData("text/plain");
      if (text) {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (
          lastFallbackPaste
          && lastFallbackPaste.kind === "text"
          && lastFallbackPaste.text === text
          && Date.now() - lastFallbackPaste.at < 400
        ) {
          lastFallbackPaste = null;
          return;
        }
        lastFallbackPaste = null;
        term.paste(text);
      }
    };

    const onDragOver = (event: DragEvent) => {
      if (event.dataTransfer?.types && Array.from(event.dataTransfer.types).includes("Files")) {
        event.preventDefault();
      }
    };

    const onDrop = (event: DragEvent) => {
      const images = extractImageFiles(event.dataTransfer);
      if (images.length > 0) {
        event.preventDefault();
        event.stopPropagation();
        void pasteImages(images);
      }
    };

    container.addEventListener("paste", onPaste, true);
    container.addEventListener("dragover", onDragOver);
    container.addEventListener("drop", onDrop);

    const observer =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => {
            scheduleResize();
          })
        : null;
    observer?.observe(container);

    const onWindowResize = () => {
      scheduleResize();
    };
    const onAppearance = () => {
      scheduleRemeasure();
    };
    const paneHost = container.closest<HTMLElement>("[data-nx-chat], .nx-pane");
    const onTransitionEnd = (event: TransitionEvent) => {
      if (event.propertyName === "width" || event.propertyName === "height") {
        scheduleResize();
      }
    };
    const fonts = typeof document !== "undefined" ? document.fonts : undefined;
    const onFontsDone = () => {
      if (!disposed) scheduleRemeasure();
    };
    window.addEventListener("resize", onWindowResize);
    window.addEventListener(APPEARANCE_CHANGED, onAppearance);
    paneHost?.addEventListener("transitionend", onTransitionEnd);
    fonts?.addEventListener?.("loadingdone", onFontsDone);
    void fonts?.ready?.then(onFontsDone);

    // Publish after xterm and its socket exist. The recipient may call
    // focus() and write() synchronously inside this callback.
    publish.current?.({ write, focus: () => term.focus(), fit: scheduleResize, restart });

    return () => {
      disposed = true;
      seeds.length = 0;
      publish.current?.(null);
      scheduleResize.cancel();
      window.removeEventListener("resize", onWindowResize);
      window.removeEventListener(APPEARANCE_CHANGED, onAppearance);
      paneHost?.removeEventListener("transitionend", onTransitionEnd);
      fonts?.removeEventListener?.("loadingdone", onFontsDone);
      if (pasteFallbackTimer !== null) {
        window.clearTimeout(pasteFallbackTimer);
        pasteFallbackTimer = null;
      }
      container.removeEventListener("paste", onPaste, true);
      container.removeEventListener("dragover", onDragOver);
      container.removeEventListener("drop", onDrop);
      osc52Sub?.dispose();
      fitRef.current = null;
      if (termRef.current === term) termRef.current = null;
      observer?.disconnect();
      dataSub.dispose();
      try {
        if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
          ws.close();
        }
      } catch {
        // ignore close race
      }
      term.dispose();
    };
    // Intentionally omit `t`, `fill`, and callback props so UI resizes, dock
    // switches, and locale toggles NEVER restart a live terminal session.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wsPath, sessionEpoch]);

  useEffect(() => {
    if (autoFocus && document.activeElement === document.body) termRef.current?.focus();
  }, [autoFocus]);

  return (
    <div
      className="nx-cli-shell"
      data-fill={fill || undefined}
      data-testid={testid}
      data-nx-terminal=""
    >
      <div className="nx-cli-bar">
        <span className="nx-cli-title">
          <span className="nx-cli-dot" data-state={state} aria-hidden="true" />
          <span className="truncate" title={title}>{title}</span>
          {clipNotice ? (
            <span
              className="nx-cli-clip-badge"
              data-tone={clipNotice.tone}
              data-testid={`${testid}-clip-status`}
              role="status"
            >
              {clipNotice.text}
            </span>
          ) : null}
        </span>
        <div className="nx-cli-actions">
          {onHistory && (
            <IconButton data-testid={`${testid}-history`} label={t("历史会话", "Conversation history")}
              onClick={onHistory}>
              <HistoryIcon />
            </IconButton>
          )}
          {pendingCopy ? (
            <Button
              variant="pen"
              size="sm"
              data-testid={`${testid}-copy-pending`}
              onClick={() => void copyPendingNow()}
            >
              {t("复制", "Copy")}
            </Button>
          ) : null}
          <Button
            variant="quiet"
            size="sm"
            data-testid={`${testid}-restart`}
            onClick={restart}
          >
            {t("重启", "Restart")}
          </Button>
          {onClose ? (
            <Button
              variant="quiet"
              size="sm"
              data-testid={`${testid}-close`}
              onClick={onClose}
            >
              {t("关闭", "Close")}
            </Button>
          ) : null}
        </div>
      </div>

      {urls.length > 0 ? (
        <div className="nx-cli-links" data-testid={`${testid}-links`}>
          {urls.map((link) => (
            <div key={link} className="nx-cli-link-row" data-testid={`${testid}-link-row`}>
              <ExternalLink href={link} className="nx-cli-link-anchor t-code-sm">
                {link}
              </ExternalLink>
              <IconButton
                size="sm"
                className="nx-cli-link-dismiss"
                data-testid={`${testid}-dismiss-link`}
                label={t("忽略此链接", "Dismiss link")}
                onClick={() => dismissUrl(link)}
              >
                <CloseIcon width={12} height={12} />
              </IconButton>
            </div>
          ))}
        </div>
      ) : null}

      {errorMsg ? (
        <p className="nx-cli-error t-micro" data-testid={`${testid}-error`}>{errorMsg}</p>
      ) : null}

      <div
        ref={hostRef}
        className="nx-cli-viewport"
        data-fill={fill || undefined}
      />
    </div>
  );
}
