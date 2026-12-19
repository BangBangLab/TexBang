import { useCallback, useEffect, useRef, useState } from "react";
import { request } from "../http";
import { useLatestRef, usePublishedHandle } from "../hooks/useStableHooks";
import { usePick } from "../i18n";
import { Button } from "../ui/Button";
import { HarnessIcon } from "../ui/HarnessIcons";

export type DshWebFrameHandle = {
  restart(): void;
  focus(): boolean;
};

type StatusPayload = {
  ready?: boolean;
  url?: string;
  error?: string;
  needsApiKey?: boolean;
};

/** Same-origin embedded iframe for native `dsh --profile web` served through
 *  TexBang's authenticated reverse proxy (`/api/projects/{projectId}/agent/dsh-web/`).
 *
 *  The lifecycle effect depends strictly on `(projectId, epoch)` so pane
 *  resizes, right/bottom dock switches, ContextPanel toggles, and locale
 *  switches never reload the embedded DSH WebUI session.
 */
export default function DshWebFrame({
  projectId,
  slotId = "",
  testid = "dsh-web-iframe",
  onConfigureAgent,
  handleRef,
}: {
  projectId: string;
  /** Optional multi-window slot id (`""` uses the primary `/dsh-web/` proxy). */
  slotId?: string;
  testid?: string;
  onConfigureAgent?: () => void;
  handleRef?: (handle: DshWebFrameHandle | null) => void;
}) {
  const t = usePick();
  const tRef = useLatestRef(t);
  const iframeRef = useRef<HTMLIFrameElement | null>(null);

  const [epoch, setEpoch] = useState(0);
  const [phase, setPhase] = useState<"loading" | "ready" | "error">("loading");
  const [iframeUrl, setIframeUrl] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [needsApiKey, setNeedsApiKey] = useState(false);

  const triggerRestart = useCallback(() => {
    setPhase("loading");
    setErrorMsg("");
    setNeedsApiKey(false);
    const encProj = encodeURIComponent(projectId);
    const restartPath = slotId
      ? `/projects/${encProj}/agent/dsh-web-slots/${encodeURIComponent(slotId)}/restart`
      : `/projects/${encProj}/agent/dsh-web-restart`;
    void request(restartPath, { method: "POST" })
      .catch(() => undefined)
      .finally(() => {
        setEpoch((n) => n + 1);
      });
  }, [projectId, slotId]);

  usePublishedHandle(
    handleRef,
    () => ({
      restart: triggerRestart,
      focus: () => {
        const frame = iframeRef.current;
        if (!frame) return false;
        frame.focus();
        return document.activeElement === frame;
      },
    }),
    // Republish after the status response mounts the iframe so the
    // parent can retry an outstanding keyboard focus request.
    [triggerRestart, phase],
  );

  useEffect(() => {
    if (!projectId) return;
    const ctrl = new AbortController();
    let cancelled = false;
    setPhase("loading");
    setErrorMsg("");
    setNeedsApiKey(false);

    const encProj = encodeURIComponent(projectId);
    const statusPath = slotId
      ? `/api/projects/${encProj}/agent/dsh-web-slots/${encodeURIComponent(slotId)}/status`
      : `/api/projects/${encProj}/agent/dsh-web-status`;
    const fallbackUrl = slotId
      ? `/api/projects/${encProj}/agent/dsh-web-slots/${encodeURIComponent(slotId)}/`
      : `/api/projects/${encProj}/agent/dsh-web/`;

    void (async () => {
      try {
        const res = await fetch(statusPath, {
          credentials: "same-origin",
          signal: ctrl.signal,
        });
        const data = (await res.json().catch(() => ({}))) as StatusPayload;
        if (cancelled) return;
        if (res.ok && data.ready) {
          setIframeUrl(data.url || fallbackUrl);
          setPhase("ready");
          return;
        }
        setNeedsApiKey(Boolean(data.needsApiKey));
        setErrorMsg(
          data.error ||
            tRef.current(
              "DSH WebUI 启动失败，请检查 API Key 或重试。",
              "Could not start DSH WebUI. Check your API key or try again.",
            ),
        );
        setPhase("error");
      } catch (err) {
        if (cancelled || ctrl.signal.aborted) return;
        setErrorMsg(
          err instanceof Error && err.message
            ? err.message
            : tRef.current("无法连接 DSH WebUI 服务。", "Could not reach DSH WebUI."),
        );
        setPhase("error");
      }
    })();

    return () => {
      cancelled = true;
      ctrl.abort();
    };
  }, [projectId, slotId, epoch]);

  return (
    <div className="nx-dsh-frame-shell" data-testid="dsh-web-shell">
      {phase === "ready" && iframeUrl ? (
        <iframe
          key={`${projectId}:${slotId}:${epoch}`}
          ref={iframeRef}
          src={iframeUrl}
          title={t("DSH 原生 WebUI", "DSH Native WebUI")}
          className="nx-dsh-iframe"
          data-testid={testid}
          allow="clipboard-read; clipboard-write"
        />
      ) : phase === "loading" ? (
        <div className="nx-dsh-state" data-testid="dsh-web-loading">
          <HarnessIcon provider="dsh" size={28} />
          <p className="t-ui font-medium text-ink">
            {t("正在启动 DSH…", "Starting DSH…")}
          </p>
        </div>
      ) : (
        <div className="nx-dsh-state" data-testid="dsh-web-error">
          <HarnessIcon provider="dsh" size={28} />
          <p className="t-ui font-medium text-ink">
            {needsApiKey
              ? t("尚未配置 DSH API Key", "DSH API key not configured")
              : t("DSH WebUI 暂不可用", "DSH WebUI unavailable")}
          </p>
          <p className="t-micro max-w-sm text-center text-ink-2">{errorMsg}</p>
          <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
            {needsApiKey && onConfigureAgent ? (
              <Button variant="pen" data-testid="dsh-web-configure" onClick={onConfigureAgent}>
                {t("配置 API Key", "Configure API key")}
              </Button>
            ) : null}
            <Button
              variant={needsApiKey ? "quiet" : "pen"}
              data-testid="dsh-web-retry"
              onClick={() => setEpoch((n) => n + 1)}
            >
              {t("重试", "Retry")}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
