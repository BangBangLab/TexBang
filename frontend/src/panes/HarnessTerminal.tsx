import { useCallback, useEffect, useRef, useState } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import { WebLinksAddon } from "@xterm/addon-web-links";
import "@xterm/xterm/css/xterm.css";
import { usePick } from "../i18n";
import { Button } from "../ui/Button";
import { ExternalLink } from "../ui/controls";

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
  /** Fill parent container (Agent pane) vs fixed inline height (Login sheet). */
  fill?: boolean;
  /** Optional test id on the outer frame. */
  testid?: string;
  /** Called when the remote process finishes (e.g. login CLI completes). */
  onExit?: (payload: TerminalExitPayload) => void;
  /** Optional close handler (shown as a button in inline login mode). */
  onClose?: () => void;
  /** Optional imperative handle ref for focusing or piping prompts into stdin. */
  handleRef?: (handle: HarnessTerminalHandle | null) => void;
};

const TERM_THEME = {
  background: "#1c1e26",
  foreground: "#ece8df",
  cursor: "#f2a65a",
  cursorAccent: "#1c1e26",
  selectionBackground: "#3b4259",
  black: "#262936",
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
  testid = "harness-terminal",
  onExit,
  onClose,
  handleRef,
}: HarnessTerminalProps) {
  const t = usePick();
  const tRef = useRef(t);
  tRef.current = t;
  const hostRef = useRef<HTMLDivElement | null>(null);
  const onExitRef = useRef(onExit);
  onExitRef.current = onExit;
  const handleCallbackRef = useRef(handleRef);
  handleCallbackRef.current = handleRef;
  const termRef = useRef<Terminal | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const fitRef = useRef<(() => void) | null>(null);

  const [state, setState] = useState<"connecting" | "live" | "exited" | "error">("connecting");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [urls, setUrls] = useState<string[]>([]);
  const [sessionEpoch, setSessionEpoch] = useState(0);

  const restart = useCallback(() => {
    setErrorMsg(null);
    setUrls([]);
    setState("connecting");
    setSessionEpoch((n) => n + 1);
  }, []);

  useEffect(() => {
    const encoder = new TextEncoder();
    const handle: HarnessTerminalHandle = {
      write: (text: string) => {
        const ws = wsRef.current;
        if (ws && ws.readyState === WebSocket.OPEN && text) {
          ws.send(encoder.encode(text));
        }
      },
      focus: () => {
        termRef.current?.focus();
      },
      fit: () => {
        fitRef.current?.();
      },
      restart,
    };
    handleCallbackRef.current?.(handle);
    return () => {
      handleCallbackRef.current?.(null);
    };
  }, [restart]);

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

    let disposed = false;
    let rafId = 0;
    let lastCols = 0;
    let lastRows = 0;
    const encoder = new TextEncoder();

    const term = new Terminal({
      cursorBlink: true,
      convertEol: false,
      fontFamily: "var(--font-mono), 'Source Code Pro', ui-monospace, monospace",
      fontSize: fill ? 13 : 12,
      lineHeight: 1.25,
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

    const measureAndFit = () => {
      if (disposed) return false;
      // Ignore 0x0 measurements while the pane is hidden/folded so xterm keeps
      // its sane dimensions instead of collapsing to 2x1.
      if (container.clientWidth < 40 || container.clientHeight < 24) return false;
      try {
        fitAddon.fit();
        return true;
      } catch {
        return false;
      }
    };

    measureAndFit();
    const initCols = Math.max(40, term.cols || 80);
    const initRows = Math.max(10, term.rows || 24);
    lastCols = initCols;
    lastRows = initRows;

    const ws = new WebSocket(buildWsUrl(wsPath, initCols, initRows));
    ws.binaryType = "arraybuffer";
    wsRef.current = ws;

    const sendResize = () => {
      if (disposed || ws.readyState !== WebSocket.OPEN) return;
      if (!measureAndFit()) return;
      const nextCols = Math.max(20, term.cols || initCols);
      const nextRows = Math.max(6, term.rows || initRows);
      if (nextCols === lastCols && nextRows === lastRows) return;
      lastCols = nextCols;
      lastRows = nextRows;
      ws.send(JSON.stringify({ type: "resize", cols: nextCols, rows: nextRows }));
    };

    const scheduleResize = () => {
      if (disposed || rafId) return;
      rafId = window.requestAnimationFrame(() => {
        rafId = 0;
        sendResize();
      });
    };
    fitRef.current = scheduleResize;

    ws.onopen = () => {
      if (disposed) return;
      setState("live");
      setErrorMsg(null);
      sendResize();
      term.focus();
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
            setUrls((prev) => (prev.includes(msg.url) ? prev : [...prev, msg.url]));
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
      setState((cur) => (cur === "error" ? cur : "exited"));
    };

    const dataSub = term.onData((data) => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(encoder.encode(data));
      }
    });

    const observer =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => {
            scheduleResize();
          })
        : null;
    observer?.observe(container);

    return () => {
      disposed = true;
      if (rafId) window.cancelAnimationFrame(rafId);
      fitRef.current = null;
      if (termRef.current === term) termRef.current = null;
      if (wsRef.current === ws) wsRef.current = null;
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
          <span>{title}</span>
        </span>
        <div className="nx-cli-actions">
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
            <ExternalLink key={link} href={link} className="t-code-sm block break-all">
              {link}
            </ExternalLink>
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
