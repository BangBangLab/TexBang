import { useEffect, useRef, useState } from "react";
import type { Provider } from "../agent-name";
import api from "../api";
import { copyText } from "../copy-path";
import { usePick } from "../i18n";
import { signInLink } from "../signin";
import { Button } from "../ui/Button";
import { ExternalLink, SecretField } from "../ui/controls";

type Failure = "busy" | "replaced" | "failed" | "timeout";

export default function GuidedLogin({
  provider, useConsole, onClose, onTerminal,
}: {
  provider: Provider;
  useConsole: boolean;
  onClose: () => void;
  onTerminal: () => void;
}) {
  const t = usePick();
  const [run, setRun] = useState({ restart: false });
  const [failure, setFailure] = useState<Failure | null>(null);
  const [link, setLink] = useState<URL | null>(null);
  const [deviceCode, setDeviceCode] = useState("");
  const [copied, setCopied] = useState(false);
  const [code, setCode] = useState("");
  const [submitted, setSubmitted] = useState(false);
  const connection = useRef<{ submit: (code: string) => void } | null>(null);
  const isDevice = provider === "codex";

  useEffect(() => {
    let closed = false;
    let attempt: string | undefined;
    let stream: EventSource | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;

    function close() {
      if (closed) return;
      closed = true;
      clearTimeout(timer);
      stream?.close();
      connection.current = null;
      if (attempt) void api.harnessLoginCancel(provider, attempt).catch(() => {});
    }

    function fail(reason: Failure) {
      if (closed) return;
      close();
      setCode("");
      setLink(null);
      setDeviceCode("");
      setFailure(reason);
    }

    async function start() {
      if (closed) return;
      timer = setTimeout(() => fail("timeout"), 30_000);
      const result = await api.harnessLoginStart(provider, useConsole, run.restart);
      const id = result.attempt;
      if (!result.ok || !id) return fail(result.busy ? "busy" : "failed");
      // The writer may have dismissed the sheet while the process started.
      if (closed) {
        await api.harnessLoginCancel(provider, id);
        return;
      }
      attempt = id;
      connection.current = {
        submit(value) {
          setSubmitted(true);
          setCode("");
          void api.harnessLoginInput(provider, value, id)
            .then((answer) => { if (!answer.ok) fail("failed"); })
            .catch(() => fail("failed"));
        },
      };
      stream = new EventSource(
        `/api/agent/harnesses/${encodeURIComponent(provider)}/login/stream?attempt=${encodeURIComponent(id)}`,
      );
      stream.onerror = () => fail("failed");
      stream.onmessage = (event) => {
        if (closed) return;
        let data;
        try {
          data = JSON.parse(event.data);
        } catch {
          return fail("failed");
        }
        if (data?.type === "url") {
          const destination = signInLink(provider, data.url);
          if (destination) {
            clearTimeout(timer);
            timer = setTimeout(() => fail("timeout"), 15 * 60_000);
            setLink(destination);
          }
        } else if (data?.type === "deviceCode" && isDevice && typeof data.code === "string"
          && /^[A-Z0-9]{4}-[A-Z0-9]{4,5}$/.test(data.code)) {
          setDeviceCode(data.code);
        } else if (data?.type === "done") {
          if (data.exitCode !== 0 || !data.status?.loggedIn) return fail("failed");
          close();
          onClose();
        } else if (data?.type === "idle" || data?.type === "replaced") {
          fail("replaced");
        }
      };
    }

    // A synchronous StrictMode cleanup should not launch a second CLI.
    queueMicrotask(() => void start().catch(() => fail("failed")));
    return close;
  }, [provider, useConsole, isDevice, run, onClose]);

  const submit = () => {
    if (code.trim() && !submitted) connection.current?.submit(code.trim());
  };

  const errors = {
    busy: t("其他页面正在登录。可在原页面完成，或在此重新开始。", "Another tab is signing in. Finish there or restart here."),
    replaced: t("登录已在其他页面重新开始。", "Sign-in moved to another tab."),
    timeout: t("未能及时完成登录。请重试或使用终端。", "Sign-in timed out. Try again or use the terminal."),
    failed: t("未能完成登录。请重试或使用终端查看详情。", "Sign-in failed. Try again or use the terminal for details."),
  };

  return (
    <>
      <div className="mt-4 flex flex-col gap-3 t-ui" data-testid="guided-login">
        {failure ? (
          <p role="alert" className="text-error">{errors[failure]}</p>
        ) : !link ? (
          <p role="status" className="text-ink-2">{t("正在获取登录链接…", "Getting a sign-in link…")}</p>
        ) : (
          <>
            <p>
              <ExternalLink href={link.href} data-testid="login-link">
                {t(`前往 ${link.hostname} 登录`, `Sign in at ${link.hostname}`)}
              </ExternalLink>
            </p>
            {isDevice ? (
              <>
                <p>{t("在新页面输入下方设备码。请勿将设备码发给他人。", "Enter this device code on the new page. Keep it private.")}</p>
                <div className="nx-agent-row nx-agent-links">
                  <code className="t-ui-lg flex-1 select-all" data-testid="login-device-code">{deviceCode || "…"}</code>
                  <Button disabled={!deviceCode} onClick={() => void copyText(deviceCode).then(setCopied)}>
                    {copied ? t("已复制", "Copied") : t("复制设备码", "Copy code")}
                  </Button>
                </div>
                <p role="status" className="t-meta text-ink-2">{t("正在等待浏览器授权…", "Waiting for browser approval…")}</p>
              </>
            ) : submitted ? (
              <p role="status" className="text-ink-2">{t("正在验证授权码…", "Verifying your code…")}</p>
            ) : (
              <>
                <p>{t("完成授权后，回到这里粘贴授权码。", "After authorizing, paste the code here.")}</p>
                <SecretField
                  frameClassName="w-full"
                  aria-label={t("授权码", "Authorization code")}
                  placeholder={t("授权码", "Authorization code")}
                  revealLabel={t("显示授权码", "Show code")}
                  hideLabel={t("隐藏授权码", "Hide code")}
                  data-testid="login-code"
                  value={code}
                  onChange={(event) => setCode(event.target.value)}
                  onKeyDown={(event) => { if (event.key === "Enter" && !event.nativeEvent.isComposing) submit(); }}
                />
              </>
            )}
          </>
        )}
      </div>
      <div className="nx-sheet-foot">
        <Button className="nx-agent-foot-spacer" data-testid="login-terminal" onClick={onTerminal}>
          {t("改用终端", "Use terminal")}
        </Button>
        <Button variant="ghost" data-testid="login-cancel" onClick={onClose}>{t("取消", "Cancel")}</Button>
        {failure ? (
          <Button variant="pen" data-testid="login-retry" onClick={() => {
            setFailure(null);
            setSubmitted(false);
            setCopied(false);
            setRun({ restart: failure === "busy" });
          }}>
            {failure === "busy" ? t("在此重新开始", "Restart here") : t("重试", "Try again")}
          </Button>
        ) : !isDevice && link && !submitted ? (
          <Button variant="pen" data-testid="login-submit" disabled={!code.trim()} onClick={submit}>
            {t("完成登录", "Finish sign-in")}
          </Button>
        ) : null}
      </div>
    </>
  );
}
