import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import api, { type HarnessesResponse, type HarnessInfo } from "../api";
import { PROVIDER_ORDER, type Provider } from "../agent-name";
import { usePick } from "../i18n";
import { Button } from "../ui/Button";
import { Field, Heading, Pressable, SecretField, Segmented } from "../ui/controls";
import { HarnessIcon } from "../ui/HarnessIcons";
import { Sheet } from "../ui/Sheet";
import GuidedLogin from "./GuidedLogin";

const HarnessTerminal = lazy(() => import("./HarnessTerminal"));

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

type LoginFlow = "account" | "console";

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
    defaultBaseUrl: "", defaultModel: "deepseek-flash", ready: false,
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
            : item.id === "dsh"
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

export type AgentSheetMode = "default" | "add" | "replace";

/** Button-first Coding Agent chooser in fixed order:
 *  CodeX, Agy, Claude Code, DSH, No agent.
 *  The selected credentials determine which chat interfaces are available.
 *  Never wraps API-key inputs in `<form>` or `type="password"` so Chrome
 *  does not trigger password-saving prompts. */
export default function AgentSheet({
  standing,
  mode = "default",
  initialProvider,
  allowNone,
  onDone,
  onClose,
}: {
  standing: AgentStanding | null;
  /** `"default"` edits the default agent; `"add"` launches another window;
   *  `"replace"` switches or configures a specific open window. */
  mode?: AgentSheetMode;
  /** Pre-selected harness when editing a specific window. */
  initialProvider?: Provider;
  /** Whether "No agent" is offered (defaults to true in `"default"` mode, false in `"add"` mode). */
  allowNone?: boolean;
  onDone: (selectedProvider?: Provider) => void;
  onClose: () => void;
}) {
  const t = usePick();
  const includeNone = allowNone ?? (mode === "default");
  const visibleOrder = includeNone
    ? PROVIDER_ORDER
    : PROVIDER_ORDER.filter((pid) => pid !== "none");
  const credentialsOnlyMode = mode === "add" || (mode === "replace" && !includeNone);

  const resolveInitialChoice = (): Provider => {
    const raw = initialProvider ?? standing?.provider ?? "claude";
    if (!includeNone && raw === "none") return "claude";
    return raw;
  };

  const [data, setData] = useState<HarnessesResponse>(() => buildFallbackResponse(standing));
  const [choice, setChoiceOnly] = useState<Provider>(resolveInitialChoice);
  const [drafts, setDrafts] = useState<Record<string, DraftCreds>>(() => initDrafts(data.harnesses));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loginFlow, setLoginFlow] = useState<LoginFlow | null>(null);
  const [useTerminal, setUseTerminal] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const userTouchedChoice = useRef(false);
  const touchedFields = useRef<Record<string, Set<keyof DraftCreds>>>({});

  const loadHarnesses = useCallback(async (syncChoice = false) => {
    try {
      const res = await api.harnesses();
      setData(res);
      if (syncChoice && !userTouchedChoice.current && mode === "default" && !initialProvider) {
        setChoiceOnly(res.activeProvider);
      }
      setDrafts((prev) => {
        const fresh = initDrafts(res.harnesses);
        for (const key of Object.keys(fresh)) {
          const prior = prev[key];
          if (!prior) continue;
          if (prior.apiKey) fresh[key].apiKey = prior.apiKey;
          const dirty = touchedFields.current[key];
          if (dirty) {
            if (dirty.has("authMode")) fresh[key].authMode = prior.authMode;
            if (dirty.has("baseUrl")) fresh[key].baseUrl = prior.baseUrl;
            if (dirty.has("model")) fresh[key].model = prior.model;
            if (dirty.has("clearApiKey")) fresh[key].clearApiKey = prior.clearApiKey;
          }
        }
        return fresh;
      });
    } catch {
      // Keep fallback state if server does not expose /agent/harnesses yet.
    } finally {
      setLoaded(true);
    }
  }, [initialProvider, mode]);

  useEffect(() => {
    void loadHarnesses(true);
  }, [loadHarnesses]);

  const setChoice = (next: Provider) => {
    userTouchedChoice.current = true;
    setError(null);
    setChoiceOnly(next);
  };

  const patchDraft = (id: Provider, patch: Partial<DraftCreds>) => {
    let dirty = touchedFields.current[id];
    if (!dirty) {
      dirty = new Set();
      touchedFields.current[id] = dirty;
    }
    for (const key of Object.keys(patch) as (keyof DraftCreds)[]) {
      dirty.add(key);
    }
    setError(null);
    setDrafts((prev) => ({
      ...prev,
      [id]: { ...(prev[id] ?? { authMode: "account", apiKey: "", baseUrl: "", model: "", clearApiKey: false }), ...patch },
    }));
  };

  const selectedInfo = data.harnesses.find((h) => h.id === choice) ?? data.harnesses[0];
  const selectedDraft = drafts[choice];
  const dismissable = mode !== "default" || Boolean(standing?.ready || data.status?.ready);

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
    const authMode = draft?.authMode || selectedInfo.authMode;

    if (choice !== "none" && authMode === "api_key") {
      const hasKey = Boolean(draft?.apiKey.trim() || (selectedInfo.hasApiKey && !draft?.clearApiKey));
      const hasBase = Boolean(draft?.baseUrl.trim());
      if (!hasKey && !hasBase) {
        setError(t("请填写 API Key 或 Base URL。", "Enter an API key or Base URL."));
        return;
      }
    }

    setBusy(true);
    try {
      const dirty = touchedFields.current[choice];
      const credsDirty = Boolean((dirty && dirty.size > 0) || draft?.apiKey.trim());
      if (credentialsOnlyMode) {
        if (credsDirty && choice !== "none") {
          await api.selectAgent({
            provider: choice,
            authMode: authMode as "account" | "api_key",
            apiKey: authMode === "api_key" ? draft?.apiKey.trim() || undefined : undefined,
            baseUrl: authMode === "api_key" ? draft?.baseUrl.trim() : undefined,
            model: draft?.model.trim() ?? "",
            clearApiKey: authMode === "api_key" ? Boolean(draft?.clearApiKey) : false,
            credentialsOnly: true,
          });
        }
        onDone(choice);
        return;
      }

      const payload =
        choice === "none"
          ? { provider: "none", applyGlobal }
          : {
              provider: choice,
              authMode: authMode as "account" | "api_key",
              apiKey: authMode === "api_key" ? draft?.apiKey.trim() || undefined : undefined,
              baseUrl: authMode === "api_key" ? draft?.baseUrl.trim() : undefined,
              model: draft?.model.trim() ?? "",
              clearApiKey: authMode === "api_key" ? Boolean(draft?.clearApiKey) : false,
              applyGlobal,
            };
      try {
        await api.selectAgent(payload);
      } catch (err: any) {
        // Fallback for legacy single-user tests mocking only /agent/provider.
        if (err?.status === 404) {
          await api.chooseProvider(
            choice,
            authMode === "api_key" ? draft?.apiKey.trim() || "" : "",
            draft?.model.trim() || "",
            authMode === "api_key" ? draft?.baseUrl.trim() : undefined,
            authMode || undefined,
          );
        } else {
          throw err;
        }
      }
      onDone(choice);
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
  const closeLogin = useCallback(() => {
    setLoginFlow(null);
    setUseTerminal(false);
    void loadHarnesses();
  }, [loadHarnesses]);

  useEffect(() => {
    // Put the keyboard back on the chosen harness after either sign-in flow.
    if (!loginFlow && document.activeElement === document.body) {
      rows.current?.querySelector<HTMLElement>('[aria-checked="true"]')?.focus();
    }
  }, [loginFlow]);

  const move = (event: React.KeyboardEvent, from: Provider) => {
    const order = visibleOrder.filter((pid) => data.harnesses.some((h) => h.id === pid));
    const at = order.indexOf(from);
    if (at < 0 || order.length === 0) return;
    let next: Provider | null = null;
    if (event.key === "ArrowDown" || event.key === "ArrowRight") next = order[(at + 1) % order.length];
    if (event.key === "ArrowUp" || event.key === "ArrowLeft") next = order[(at + order.length - 1) % order.length];
    if (!next) return;
    event.preventDefault();
    setChoice(next);
    rows.current?.querySelector<HTMLElement>(`[data-choice="${next}"]`)?.focus();
  };

  // Keep unsaved credentials here while the login replaces the list.
  if (loginFlow) {
    const query = loginFlow === "console" ? "?console=1" : "";
    return (
      <Sheet
        open
        onClose={closeLogin}
        labelledBy="agent-heading"
        testid="agent-sheet"
        className={useTerminal ? "nx-agent-login" : "nx-agent-sheet"}
        width={useTerminal ? 1152 : 488}
      >
        <Heading level={2} display id="agent-heading" className="flex items-center gap-2">
          <HarnessIcon provider={choice} size={24} />
          {t(`登录 ${selectedInfo.name}`, `Sign in to ${selectedInfo.name}`)}
        </Heading>
        {!useTerminal ? (
          <GuidedLogin
            provider={choice}
            useConsole={loginFlow === "console"}
            onClose={closeLogin}
            onTerminal={() => setUseTerminal(true)}
          />
        ) : (
          <Suspense fallback={<div className="nx-agent-log">{t("正在启动隔离终端…", "Starting isolated CLI…")}</div>}>
            <HarnessTerminal
              fill
              autoFocus
              wsPath={`/api/agent/harnesses/${encodeURIComponent(choice)}/login/ws${query}`}
              title={loginFlow === "console" ? "Console / SSO" : `${selectedInfo.name} CLI`}
              testid={`${choice}-login-terminal`}
              onExit={({ status }) => {
                if (status?.loggedIn) closeLogin();
                else void loadHarnesses();
              }}
              onClose={closeLogin}
            />
          </Suspense>
        )}
      </Sheet>
    );
  }

  return (
    <Sheet
      open
      onClose={dismissable ? onClose : () => undefined}
      labelledBy="agent-heading"
      testid="agent-sheet"
      className="nx-agent-sheet"
      width={680}
      data-first={dismissable ? undefined : ""}
    >
      <Heading level={2} display id="agent-heading">
        {mode === "add" ? t("新建写作助手", "New Coding Agent") : t("写作助手", "Coding Agent")}
      </Heading>

      <div ref={rows} role="radiogroup" aria-label={t("写作助手", "Coding Agent")} className="mt-2">
        {visibleOrder.map((pid) => {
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

              {on && loaded && item.id !== "none" && item.installed ? (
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

                  {item.id === "agy" ? (
                    <p className="t-meta text-ink-2">
                      {t("使用 Google 账号登录后，默认打开图形对话。", "Sign in with Google to open graphical chat by default.")}
                    </p>
                  ) : item.id === "codex" || item.id === "claude" ? (
                    <p className="t-meta text-ink-2">
                      {activeMode === "account"
                        ? t("托管实例上的订阅账号使用原生终端。图形对话需配置 API Key 或自定义端点。", "Hosted instances use the terminal for subscriptions. Graphical chat requires an API key or custom endpoint.")
                        : t("配置 API Key 或自定义端点后，默认打开图形对话。", "An API key or custom endpoint opens graphical chat by default.")}
                    </p>
                  ) : null}

                  {activeMode === "account" && item.supportsAccount ? (
                    <AccountLoginPanel
                      item={item}
                      onLogin={setLoginFlow}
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
        {!credentialsOnlyMode && data.hasPersonalSelection ? (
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
        {!credentialsOnlyMode && data.canManageGlobal && selectedInfo?.installed ? (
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
              : mode === "add"
                ? t(`启动 ${selectedInfo?.name ?? ""}`, `Start ${selectedInfo?.name ?? ""}`)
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
  const keyTestId = `${item.id}-key`;
  const baseTestId = `${item.id}-base-url`;
  const modelTestId = `${item.id}-model`;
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
  onLogin,
  onRefreshed,
  onError,
}: {
  item: HarnessInfo;
  onLogin: (flow: LoginFlow) => void;
  onRefreshed: () => void;
  onError: (message: string | null) => void;
}) {
  const t = usePick();
  const start = (flow: LoginFlow) => {
    onError(null);
    onLogin(flow);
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

  return (
    <div className="nx-agent-row">
      <Button
        variant="ghost"
        size="sm"
        data-testid={`${item.id}-sign-in`}
        onClick={() => start("account")}
      >
        {item.accountLoggedIn ? t("重新登录", "Re-sign in") : t("登录", "Sign in")}
      </Button>
      {item.id === "claude" ? (
        <Button size="inline" data-testid="claude-console" onClick={() => start("console")}>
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
  );
}
