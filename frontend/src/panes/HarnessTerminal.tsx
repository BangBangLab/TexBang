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

type HarnessTerminalProps = {
  /** API WebSocket path starting with `/api/...` (query string optional). */
  wsPath: string;
  /** Compact title shown in the terminal bar (e.g. `CodeX CLI`). */
  title: string;
  /** Fill parent column height (Chat CLI view) vs fixed inline height (Login sheet). */
  fill?: boolean;
  /** Optional test id on the outer frame. */
  testid?: string;
  /** Called when the remote process finishes (e.g. login CLI completes). */
  onExit?: (payload: TerminalExitPayload) => void;
  /** Optional close handler (shown as a button in inline login mode). */
  onClose?: () => void;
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

/** Lazy-loaded interactive xterm.js terminal bound to a sandboxed server PTY WebSocket. */
export default function HarnessTerminal({
  wsPath,
  title,
  fill = false,
  testid = "harness-terminal",
  onExit,
  onClose,
}: HarnessTerminalProps) {
  const t = usePick();
  const hostRef = useRef<HTMLDivElement | null>(null);
  const onExitRef = useRef(onExit);
  onExitRef.current = onExit;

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
    const container = hostRef.current;
    if (!container) return;

    let disposed = false;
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

    try {
      fitAddon.fit();
    } catch {
      // jsdom or hidden layout fallback
    }
    const initCols = Math.max(40, term.cols || 80);
    const initRows = Math.max(10, term.rows || 24);

    const ws = new WebSocket(buildWsUrl(wsPath, initCols, initRows));
    ws.binaryType = "arraybuffer";

    const sendResize = () => {
      if (disposed || ws.readyState !== WebSocket.OPEN) return;
      try {
        fitAddon.fit();
      } catch {
        return;
      }
      ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
    };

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
            setErrorMsg(String(msg.message || t("终端连接失败。", "Terminal error.")));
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
      setErrorMsg((cur) => cur || t("终端连接异常。", "Terminal connection error."));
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
            sendResize();
          })
        : null;
    observer?.observe(container);

    return () => {
      disposed = true;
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
  }, [wsPath, fill, sessionEpoch, t]);

  return (
    <div className="nx-cli-shell" data-fill={fill || undefined} data-testid={testid}>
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
