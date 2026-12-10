import { useCallback, useEffect, useRef, useState } from "react";
import api, { type HarnessesResponse, type HarnessInfo } from "../api";
import { PROVIDER_ORDER, type Provider } from "../agent-name";
import { usePick } from "../i18n";
import { loginRefusal } from "../signin";
import { Button } from "../ui/Button";
import { ExternalLink, Field, Heading, Pressable, SecretField, Segmented } from "../ui/controls";
import { HarnessIcon } from "../ui/HarnessIcons";
import { Sheet } from "../ui/Sheet";

export type AgentStanding = {
  provider: Provider;
  ready: boolean;
  authMode?: "account" | "api_key" | "";
  source?: string;
  model?: string;
  keyTail?: string;
  baseUrl?: string;
  accountLabel?: string;
  email?: string;
};

type DraftCreds = {
  authMode: "account" | "api_key";
  apiKey: string;
  baseUrl: string;
  model: string;
  clearApiKey: boolean;
};

const FALLBACK_HARNESSES: HarnessInfo[] = [
  {
    id: "codex", name: "CodeX", kind: "cli", installed: true, version: "",
    supportsAccount: true, supportsApiKey: true, accountLoggedIn: false, accountLabel: "", reason: "",
    authMode: "account", hasApiKey: false, keyTail: "", baseUrl: "", model: "",
    defaultBaseUrl: "", defaultModel: "", ready: false,
  },
  {
    id: "agy", name: "Agy", kind: "cli", installed: true, version: "",
    supportsAccount: true, supportsApiKey: false, accountLoggedIn: false, accountLabel: "", reason: "",
    authMode: "account", hasApiKey: false, keyTail: "", baseUrl: "", model: "",
    defaultBaseUrl: "", defaultModel: "", ready: false,
  },
  {
    id: "claude", name: "Claude Code", kind: "cli", installed: true, version: "",
    supportsAccount: true, supportsApiKey: true, accountLoggedIn: false, accountLabel: "", reason: "",
    authMode: "account", hasApiKey: false, keyTail: "", baseUrl: "", model: "",
    defaultBaseUrl: "", defaultModel: "", ready: false,
  },
  {
    id: "dsh", name: "DSH", kind: "cli", installed: true, version: "",
    supportsAccount: false, supportsApiKey: true, accountLoggedIn: false, accountLabel: "", reason: "",
    authMode: "api_key", hasApiKey: false, keyTail: "", baseUrl: "", model: "",
    defaultBaseUrl: "", defaultModel: "deepseek-v4-flash", ready: false,
  },
  {
    id: "openai", name: "Bang Harness", kind: "builtin", installed: true, version: "",
    supportsAccount: false, supportsApiKey: true, accountLoggedIn: false, accountLabel: "", reason: "",
    authMode: "api_key", hasApiKey: false, keyTail: "", baseUrl: "", model: "",
    defaultBaseUrl: "", defaultModel: "gpt-4o", ready: false,
  },
  {
    id: "none", name: "No agent", kind: "none", installed: true, version: "",
    supportsAccount: false, supportsApiKey: false, accountLoggedIn: false, accountLabel: "", reason: "",
    authMode: "", hasApiKey: false, keyTail: "", baseUrl: "", model: "",
    defaultBaseUrl: "", defaultModel: "", ready: true,
  },
];

function buildFallbackResponse(standing: AgentStanding | null): HarnessesResponse {
  const active: Provider = standing?.provider ?? "claude";
  return {
    harnesses: FALLBACK_HARNESSES.map((item) => {
      if (item.id !== active || !standing) return item;
      const mode: "account" | "api_key" | "" =
        item.id === "none"
          ? ""
          : item.id === "agy"
            ? "account"
            : item.id === "dsh" || item.id === "openai"
              ? "api_key"
              : (standing.authMode as "account" | "api_key") || (standing.keyTail || standing.baseUrl ? "api_key" : "account");
      return {
        ...item,
        authMode: mode,
        accountLoggedIn: mode === "account" ? standing.ready : false,
        accountLabel: standing.accountLabel || standing.email || "",
        hasApiKey: Boolean(standing.keyTail),
        keyTail: standing.keyTail || "",
        baseUrl: standing.baseUrl || "",
        model: standing.model || "",
        ready: standing.ready,
      };
    }),
    activeProvider: active,
    activeAuthMode: standing?.authMode ?? "",
    activeSource: standing?.source ?? "instance",
    hasPersonalSelection: standing?.source === "personal",
    canManageAccounts: true,
    canManageGlobal: false,
    status: {
      provider: active,
      ready: Boolean(standing?.ready),
      model: standing?.model,
      keyTail: standing?.keyTail,
      baseUrl: standing?.baseUrl,
      email: standing?.email,
    },
  };
}

function initDrafts(harnesses: HarnessInfo[]): Record<string, DraftCreds> {
  const map: Record<string, DraftCreds> = {};
  for (const h of harnesses) {
    if (h.id === "none") continue;
    const mode: "account" | "api_key" =
      !h.supportsAccount
        ? "api_key"
        : !h.supportsApiKey
          ? "account"
          : h.authMode === "api_key"
            ? "api_key"
            : "account";
    map[h.id] = {
      authMode: mode,
      apiKey: "",
      baseUrl: h.baseUrl || "",
      model: h.model || "",
      clearApiKey: false,
    };
  }
  return map;
}

/** Button-first Coding Agent chooser in fixed order:
 *  CodeX, Agy, Claude Code, DSH, Bang Harness, No agent.
 *  Never wraps API-key inputs in `<form>` or `type="password"` so Chrome
 *  does not trigger password-saving prompts. */
export default function AgentSheet({
  standing,
  onDone,
  onClose,
}: {
  standing: AgentStanding | null;
  onDone: () => void;
  onClose: () => void;
}) {
  const t = usePick();
  const [data, setData] = useState<HarnessesResponse>(() => buildFallbackResponse(standing));
  const [choice, setChoiceOnly] = useState<Provider>(standing?.provider ?? "claude");
  const [drafts, setDrafts] = useState<Record<string, DraftCreds>>(() => initDrafts(data.harnesses));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const loadHarnesses = useCallback(async (syncChoice = false) => {
    try {
      const res = await api.harnesses();
      setData(res);
      if (syncChoice) setChoiceOnly(res.activeProvider);
      setDrafts((prev) => {
        const fresh = initDrafts(res.harnesses);
        for (const key of Object.keys(fresh)) {
          if (prev[key]?.apiKey) fresh[key].apiKey = prev[key].apiKey;
        }
        return fresh;
      });
    } catch {
      // Keep fallback state if server does not expose /agent/harnesses yet.
    }
  }, []);

  useEffect(() => {
    void loadHarnesses(true);
  }, [loadHarnesses]);

  const setChoice = (next: Provider) => {
    setError(null);
    setChoiceOnly(next);
  };

  const patchDraft = (id: Provider, patch: Partial<DraftCreds>) => {
    setError(null);
    setDrafts((prev) => ({
      ...prev,
      [id]: { ...(prev[id] ?? { authMode: "account", apiKey: "", baseUrl: "", model: "", clearApiKey: false }), ...patch },
    }));
  };

  const selectedInfo = data.harnesses.find((h) => h.id === choice) ?? data.harnesses[0];
  const selectedDraft = drafts[choice];
  const dismissable = Boolean(standing?.ready || data.status?.ready);

  const displayTitle = (item: HarnessInfo) =>
    item.id === "none" ? t("不使用助手", "No agent") : item.name;

  const badgeFor = (item: HarnessInfo): { label: string; tone: "ready" | "warn" | "idle" } | null => {
    if (item.id === "none") return null;
    if (!item.installed) return { label: t("未安装", "Not installed"), tone: "warn" };
    const draft = drafts[item.id];
    const mode = draft?.authMode || item.authMode;
    if (mode === "api_key") {
      if (item.hasApiKey || item.baseUrl || draft?.apiKey.trim() || draft?.baseUrl.trim()) {
        return { label: "API Key", tone: "ready" };
      }
      return { label: t("未配置 Key", "Key needed"), tone: "idle" };
    }
    if (item.accountLoggedIn) {
      return { label: item.accountLabel ? `${t("已登录", "Signed in")} · ${item.accountLabel}` : t("已登录", "Signed in"), tone: "ready" };
    }
    return { label: t("未登录", "Sign in"), tone: "idle" };
  };

  const canConfirm = (() => {
    if (busy || !selectedInfo) return false;
    if (choice === "none") return true;
    if (!selectedInfo.installed) return false;
    const mode = selectedDraft?.authMode || selectedInfo.authMode;
    if (mode === "account") {
      return selectedInfo.accountLoggedIn;
    }
    return true;
  })();

  const saveSelection = async (applyGlobal = false) => {
    setError(null);
    if (!selectedInfo) return;
    const draft = selectedDraft;
    const mode = draft?.authMode || selectedInfo.authMode;

    if (choice !== "none" && mode === "api_key") {
      const hasKey = Boolean(draft?.apiKey.trim() || (selectedInfo.hasApiKey && !draft?.clearApiKey));
      const hasBase = Boolean(draft?.baseUrl.trim());
      if (!hasKey && !hasBase) {
        setError(t("请填写 API Key 或 Base URL。", "Enter an API key or Base URL."));
        return;
      }
      if (choice === "openai" && hasBase && !hasKey && !(draft?.model.trim() || selectedInfo.model)) {
        setError(t("填写本地 Base URL 且无 Key 时，请填写模型名称。", "Enter a model name when using a local Base URL without a key."));
        return;
      }
    }

    setBusy(true);
    try {
      const payload =
        choice === "none"
          ? { provider: "none", applyGlobal }
          : {
              provider: choice,
              authMode: mode as "account" | "api_key",
              apiKey: mode === "api_key" ? draft?.apiKey.trim() || undefined : undefined,
              baseUrl: mode === "api_key" ? draft?.baseUrl.trim() : undefined,
              model: draft?.model.trim() ?? "",
              clearApiKey: mode === "api_key" ? Boolean(draft?.clearApiKey) : false,
              applyGlobal,
            };
      try {
        await api.selectAgent(payload);
      } catch (err: any) {
        // Fallback for legacy single-user tests mocking only /agent/provider.
        if (err?.status === 404) {
          await api.chooseProvider(
            choice,
            mode === "api_key" ? draft?.apiKey.trim() || "" : "",
            draft?.model.trim() || "",
            mode === "api_key" ? draft?.baseUrl.trim() : undefined,
            mode || undefined,
          );
        } else {
          throw err;
        }
      }
      onDone();
    } catch (problem: any) {
      setError(problem?.message || t("保存失败。", "Could not save."));
    } finally {
      setBusy(false);
    }
  };

  const resetPersonal = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.selectAgent({ provider: choice, resetToDefault: true });
      onDone();
    } catch (problem: any) {
      setError(problem?.message || t("恢复默认失败。", "Could not reset."));
    } finally {
      setBusy(false);
    }
  };

  const rows = useRef<HTMLDivElement | null>(null);
  const move = (event: React.KeyboardEvent, from: Provider) => {
    const order = data.harnesses.map((h) => h.id);
    const at = order.indexOf(from);
    let next: Provider | null = null;
    if (event.key === "ArrowDown" || event.key === "ArrowRight") next = order[(at + 1) % order.length];
    if (event.key === "ArrowUp" || event.key === "ArrowLeft") next = order[(at + order.length - 1) % order.length];
    if (!next) return;
    event.preventDefault();
    setChoice(next);
    rows.current?.querySelector<HTMLElement>(`[data-choice="${next}"]`)?.focus();
  };

  return (
    <Sheet
      open
      onClose={dismissable ? onClose : () => undefined}
      labelledBy="agent-heading"
      testid="agent-sheet"
      width={560}
      data-first={dismissable ? undefined : ""}
    >
      <Heading level={2} display id="agent-heading">{t("写作助手", "Coding Agent")}</Heading>

      <div ref={rows} role="radiogroup" aria-label={t("写作助手", "Coding Agent")} className="mt-2">
        {PROVIDER_ORDER.map((pid) => {
          const item = data.harnesses.find((h) => h.id === pid);
          if (!item) return null;
          const on = choice === item.id;
          const badge = badgeFor(item);
          const draft = drafts[item.id];
          const activeMode: "account" | "api_key" =
            !item.supportsAccount
              ? "api_key"
              : !item.supportsApiKey
                ? "account"
                : draft?.authMode || (item.authMode === "api_key" ? "api_key" : "account");

          return (
            <div
              key={item.id}
              className="nx-agent-option"
              data-on={on || undefined}
              data-unavailable={!item.installed || undefined}
            >
              <Pressable
                type="button"
                className="nx-agent-choice"
                data-choice={item.id}
                data-testid={`agent-${item.id}`}
                role="radio"
                aria-checked={on}
                tabIndex={on ? 0 : -1}
                onClick={() => setChoice(item.id)}
                onKeyDown={(event) => move(event, item.id)}
              >
                <span className="nx-agent-radio" aria-hidden="true" />
                <span className="nx-harness-tile">
                  <HarnessIcon provider={item.id} size={18} />
                </span>
                <span className="nx-agent-head-meta">
                  <span className="nx-agent-title">{displayTitle(item)}</span>
                  {item.installed && item.version ? (
                    <span className="nx-agent-ver">v{item.version}</span>
                  ) : null}
                </span>
                {badge ? (
                  <span className="nx-agent-badge" data-tone={badge.tone}>{badge.label}</span>
                ) : null}
              </Pressable>

              {on && item.id !== "none" && item.installed ? (
                <div
                  className="nx-agent-setup"
                  data-testid={item.id === "claude" ? "claude-setup" : `${item.id}-setup`}
                >
                  {item.supportsAccount && item.supportsApiKey ? (
                    <div className="nx-agent-row">
                      <Segmented
                        label={t("认证方式", "Authentication mode")}
                        value={activeMode}
                        options={[
                          {
                            value: "account",
                            label: t("账号登录", "Account"),
                            testid: `${item.id}-mode-account`,
                          },
                          {
                            value: "api_key",
                            label: "API Key",
                            testid: `${item.id}-mode-apikey`,
                          },
                        ]}
                        onChange={(next) => patchDraft(item.id, { authMode: next as "account" | "api_key" })}
                      />
                    </div>
                  ) : null}

                  {activeMode === "account" && item.supportsAccount ? (
                    <AccountLoginPanel
                      item={item}
                      canManageAccounts={data.canManageAccounts}
                      onSwitchToKey={
                        item.supportsApiKey ? () => patchDraft(item.id, { authMode: "api_key" }) : undefined
                      }
                      onRefreshed={() => void loadHarnesses(false)}
                      onError={setError}
                    />
                  ) : null}

                  {activeMode === "api_key" && item.supportsApiKey && draft ? (
                    <ApiKeyPanel
                      item={item}
                      draft={draft}
                      onChange={(patch) => patchDraft(item.id, patch)}
                    />
                  ) : null}
                </div>
              ) : null}
            </div>
          );
        })}
      </div>

      {error ? <p className="t-meta mt-3 text-error" data-testid="agent-error">{error}</p> : null}

      <div className="nx-sheet-foot">
        {data.hasPersonalSelection ? (
          <Button
            variant="quiet"
            className="nx-agent-foot-spacer"
            disabled={busy}
            data-testid="agent-reset-personal"
            onClick={() => void resetPersonal()}
          >
            {t("恢复默认", "Reset")}
          </Button>
        ) : null}
        {dismissable ? (
          <Button variant="quiet" data-testid="agent-cancel" onClick={onClose}>
            {t("取消", "Cancel")}
          </Button>
        ) : null}
        {data.canManageGlobal && selectedInfo?.installed ? (
          <Button
            variant="ghost"
            disabled={!canConfirm}
            data-testid="agent-apply-global"
            onClick={() => void saveSelection(true)}
          >
            {t("设为全站默认", "Set default")}
          </Button>
        ) : null}
        <Button
          variant="pen"
          data-testid="agent-confirm"
          disabled={!canConfirm}
          onClick={() => void saveSelection(false)}
        >
          {busy
            ? t("保存中…", "Saving…")
            : choice === "none"
              ? t("不使用助手", "No agent")
              : t(`使用 ${selectedInfo?.name ?? ""}`, `Use ${selectedInfo?.name ?? ""}`)}
        </Button>
      </div>
    </Sheet>
  );
}

function ApiKeyPanel({
  item,
  draft,
  onChange,
}: {
  item: HarnessInfo;
  draft: DraftCreds;
  onChange: (patch: Partial<DraftCreds>) => void;
}) {
  const t = usePick();
  const isOpenAi = item.id === "openai";
  const keyTestId = isOpenAi ? "openai-key" : `${item.id}-key`;
  const baseTestId = isOpenAi ? "openai-base-url" : `${item.id}-base-url`;
  const modelTestId = isOpenAi ? "openai-model" : `${item.id}-model`;
  const keptTail = !draft.clearApiKey && item.hasApiKey ? item.keyTail : "";

  return (
    <>
      <SecretField
        value={draft.apiKey}
        placeholder={
          keptTail
            ? t(`API Key（已保存 *${keptTail}，留空不变）`, `API Key (*${keptTail} saved, blank to keep)`)
            : "API Key (sk-…)"
        }
        aria-label={`${item.name} API Key`}
        revealLabel={t("显示密钥", "Show key")}
        hideLabel={t("隐藏密钥", "Hide key")}
        data-testid={keyTestId}
        frameClassName="w-full"
        onChange={(event) => onChange({ apiKey: event.target.value, clearApiKey: false })}
      />
      <div className="nx-agent-fields-grid">
        <Field
          value={draft.baseUrl}
          autoComplete="off"
          autoCorrect="off"
          autoCapitalize="off"
          spellCheck={false}
          data-lpignore="true"
          data-1p-ignore="true"
          data-form-type="other"
          placeholder={
            item.defaultBaseUrl
              ? `Base URL (${item.defaultBaseUrl})`
              : t("Base URL（可选）", "Base URL (optional)")
          }
          aria-label={`${item.name} Base URL`}
          data-testid={baseTestId}
          frameClassName="w-full"
          className="nx-field-mono"
          onChange={(event) => onChange({ baseUrl: event.target.value })}
        />
        <Field
          value={draft.model}
          autoComplete="off"
          autoCorrect="off"
          autoCapitalize="off"
          spellCheck={false}
          data-lpignore="true"
          data-1p-ignore="true"
          data-form-type="other"
          placeholder={
            item.defaultModel
              ? `Model (${item.defaultModel})`
              : t("Model（可选）", "Model (optional)")
          }
          aria-label={`${item.name} Model`}
          data-testid={modelTestId}
          frameClassName="w-full"
          className="nx-field-mono"
          onChange={(event) => onChange({ model: event.target.value })}
        />
      </div>
      {item.hasApiKey && !draft.clearApiKey ? (
        <div className="nx-agent-row">
          <Button
            size="inline"
            data-testid={`${item.id}-clear-key`}
            onClick={() => onChange({ apiKey: "", clearApiKey: true })}
          >
            {t("清除已保存密钥", "Clear saved key")}
          </Button>
        </div>
      ) : null}
    </>
  );
}

function AccountLoginPanel({
  item,
  canManageAccounts,
  onSwitchToKey,
  onRefreshed,
  onError,
}: {
  item: HarnessInfo;
  canManageAccounts: boolean;
  onSwitchToKey?: () => void;
  onRefreshed: () => void;
  onError: (message: string | null) => void;
}) {
  const t = usePick();
  const [output, setOutput] = useState("");
  const [urls, setUrls] = useState<string[]>([]);
  const [code, setCode] = useState("");
  const [running, setRunning] = useState(false);
  const [elsewhere, setElsewhere] = useState<{ console: boolean } | null>(null);
  const source = useRef<EventSource | null>(null);
  const logRef = useRef<HTMLPreElement | null>(null);

  useEffect(() => () => source.current?.close(), []);
  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [output]);

  const start = async (consoleFlow = false, restart = false) => {
    onError(null);
    setOutput("");
    setUrls([]);
    setRunning(true);
    setElsewhere(null);
    try {
      const answer = await api.harnessLoginStart(item.id, consoleFlow, restart);
      const refused = loginRefusal(answer);
      if (refused) {
        onError(refused);
        setRunning(false);
        if (answer?.busy) setElsewhere({ console: consoleFlow });
        return;
      }
    } catch (problem: any) {
      onError(problem?.message || t("无法启动终端登录。", "Could not start terminal login."));
      setRunning(false);
      return;
    }

    source.current?.close();
    const stream = new EventSource(`/api/agent/harnesses/${encodeURIComponent(item.id)}/login/stream`);
    source.current = stream;
    stream.onmessage = (event) => {
      let payload: any;
      try {
        payload = JSON.parse(event.data);
      } catch {
        return;
      }
      if (payload.type === "output") setOutput((cur) => cur + payload.text);
      if (payload.type === "url" && payload.url) {
        setUrls((cur) => (cur.includes(payload.url) ? cur : [...cur, payload.url]));
      }
      if (payload.type === "replaced") {
        stream.close();
        setRunning(false);
        onError(t("另一个标签页发起了登录。", "Another tab started sign-in."));
        return;
      }
      if (payload.type === "done") {
        stream.close();
        setRunning(false);
        onRefreshed();
        if (!payload.status?.loggedIn) {
          onError(t("登录未完成，请重试。", "Sign-in did not complete."));
        }
      }
    };
  };

  const signOut = async () => {
    onError(null);
    try {
      const res = await api.harnessLogout(item.id);
      if (res?.ok === false) onError(res.error || t("退出失败。", "Sign-out failed."));
      onRefreshed();
    } catch (problem: any) {
      onError(problem?.message || t("退出失败。", "Sign-out failed."));
    }
  };

  const sendCode = () => {
    if (!code.trim()) return;
    api.harnessLoginInput(item.id, code).catch(() => undefined);
    setCode("");
  };

  const extractedLinks = Array.from(
    new Set([...urls, ...(output.match(/https?:\/\/[^\s"'<>]+/g) ?? [])]),
  );

  if (!canManageAccounts) {
    return (
      <div className="nx-agent-row">
        <span className="t-micro text-ink-3">
          {item.accountLoggedIn
            ? t("管理员已登录", "Signed in by admin")
            : t("待管理员登录", "Admin sign-in required")}
        </span>
        {onSwitchToKey ? (
          <Button variant="ghost" size="sm" onClick={onSwitchToKey}>
            {t("使用 API Key", "Use API Key")}
          </Button>
        ) : null}
      </div>
    );
  }

  return (
    <>
      {!running ? (
        <div className="nx-agent-row">
          <Button
            variant="ghost"
            size="sm"
            data-testid={item.id === "claude" ? "claude-sign-in" : `${item.id}-sign-in`}
            onClick={() => void start(false)}
          >
            {item.accountLoggedIn ? t("重新登录", "Re-sign in") : t("终端登录", "Sign in")}
          </Button>
          {item.id === "claude" ? (
            <Button size="inline" data-testid="claude-console" onClick={() => void start(true)}>
              Console / SSO
            </Button>
          ) : null}
          {item.accountLoggedIn ? (
            <Button
              variant="quiet"
              size="sm"
              data-testid={`${item.id}-sign-out`}
              onClick={() => void signOut()}
            >
              {t("退出登录", "Sign out")}
            </Button>
          ) : null}
        </div>
      ) : null}

      {elsewhere && !running ? (
        <div className="nx-agent-row">
          <Button variant="ghost" size="sm" data-testid="login-restart" onClick={() => void start(elsewhere.console, true)}>
            {t("在此重新开始", "Restart here")}
          </Button>
        </div>
      ) : null}

      {extractedLinks.length > 0 ? (
        <div className="nx-agent-links">
          {extractedLinks.map((link) => (
            <ExternalLink key={link} href={link} className="t-code-sm block break-all">
              {link}
            </ExternalLink>
          ))}
        </div>
      ) : null}

      {running ? (
        <>
          <pre ref={logRef} className="nx-agent-log">{output || t("正在启动…", "Starting…")}</pre>
          <div className="nx-agent-row">
            <Field
              value={code}
              autoComplete="off"
              data-form-type="other"
              placeholder={t("粘贴授权码", "Paste code")}
              aria-label={t("授权码", "Authorization code")}
              frameClassName="min-w-0 flex-1"
              className="nx-field-mono"
              onChange={(event) => setCode(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") sendCode();
              }}
            />
            <Button variant="ghost" size="sm" onClick={sendCode}>
              {t("发送", "Send")}
            </Button>
            <Button
              variant="quiet"
              size="sm"
              onClick={async () => {
                await api.harnessLoginCancel(item.id).catch(() => undefined);
                source.current?.close();
                setRunning(false);
              }}
            >
              {t("取消", "Cancel")}
            </Button>
          </div>
        </>
      ) : null}
    </>
  );
}
