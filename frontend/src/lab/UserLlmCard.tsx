import { useCallback, useEffect, useState } from "react";
import { pick, usePick } from "../i18n";
import { Button } from "../ui/Button";
import { Field, SecretField } from "../ui/controls";
import { labApi, type UserLlmState } from "./api";

/** Per-user LLM API key and endpoint override rendered inside AccessCard in lab mode. */
export default function UserLlmCard() {
  const t = usePick();
  const [data, setData] = useState<UserLlmState | null>(null);
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    try {
      const res = await labApi.userLlm();
      setData(res);
      setBaseUrl(res.personal.baseUrl || "");
      setModel(res.personal.model || "");
    } catch {
      // Quietly omit if endpoint is unavailable.
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (!data) return null;

  const sourceLabel =
    data.effective.source === "personal"
      ? t("个人 API 覆盖", "Personal API override")
      : data.effective.source === "lab"
        ? t("实验室 LLM 网关", "Lab LLM gateway")
        : t("服务器默认配置", "Server default");

  const onSave = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await labApi.updateUserLlm({
        baseUrl: baseUrl.trim(),
        model: model.trim(),
        apiKey: apiKey.trim() || undefined,
      });
      setData(updated);
      setApiKey("");
      setNotice(pick("个人 LLM 设置已保存。", "Personal LLM settings saved."));
    } catch (err: any) {
      setError(err?.message || pick("无法保存个人 LLM 设置。", "Could not save personal LLM settings."));
    } finally {
      setBusy(false);
    }
  };

  const onReset = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await labApi.clearUserLlm();
      setData(updated);
      setBaseUrl("");
      setModel("");
      setApiKey("");
      setNotice(pick("已恢复使用实验室 LLM 网关。", "Reverted to lab LLM gateway."));
    } catch (err: any) {
      setError(err?.message || pick("无法清除个人 LLM 覆盖。", "Could not clear personal LLM override."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-3 border-t border-surface-3 pt-2.5" data-testid="user-llm-card">
      <div className="nx-section-label">{t("个人 Web 助手 API（可选）", "Personal Web Agent API (optional)")}</div>
      <p className="t-micro mb-2 text-ink-3">
        {t("当前生效来源：", "Active source: ")}<span className="text-ink-2">{sourceLabel}</span>
        {data.effective.model ? ` (${data.effective.model})` : ""}
        {t(
          "。可使用你自己的 OpenAI 兼容接口或密钥进行覆盖；密钥仅你自己可用，绝不共享。",
          ". Override with your own OpenAI-compatible endpoint or key; your key is never shared with other lab members.",
        )}
      </p>

      <div className="flex flex-col gap-1.5">
        <Field
          value={baseUrl}
          autoComplete="off"
          data-form-type="other"
          onChange={(e) => setBaseUrl(e.target.value)}
          placeholder={t("Base URL（可选，如 https://api.openai.com/v1）", "Base URL (optional, e.g. https://api.openai.com/v1)")}
          aria-label={t("个人 LLM Base URL", "Personal LLM base URL")}
          frameClassName="w-full"
          data-testid="user-llm-base-url"
        />
        <Field
          value={model}
          autoComplete="off"
          data-form-type="other"
          onChange={(e) => setModel(e.target.value)}
          placeholder={t("模型（如 gpt-4o）", "Model (e.g. gpt-4o)")}
          aria-label={t("个人 LLM 模型", "Personal LLM model")}
          frameClassName="w-full"
          data-testid="user-llm-model"
        />
        <SecretField
          value={apiKey}
          onChange={(e) => setApiKey(e.target.value)}
          revealLabel={t("显示密钥", "Show key")}
          hideLabel={t("隐藏密钥", "Hide key")}
          placeholder={
            data.personal.hasApiKey
              ? t(
                  `已保存末尾为 ${data.personal.keyTail || "****"} 的密钥（留空则保持不变）`,
                  `Saved key ending in ${data.personal.keyTail || "****"} (leave blank to keep)`,
                )
              : t("个人 API Key (sk-...)", "Personal API key (sk-...)")
          }
          aria-label={t("个人 LLM API Key", "Personal LLM API key")}
          frameClassName="w-full"
          data-testid="user-llm-api-key"
        />
      </div>

      {error ? (
        <p className="t-micro mt-1.5 text-error" data-testid="user-llm-error">
          {error}
        </p>
      ) : null}
      {notice ? (
        <p className="t-micro mt-1.5 text-ok" data-testid="user-llm-notice">
          {notice}
        </p>
      ) : null}

      <div className="mt-2 flex items-center justify-end gap-1.5">
        {data.hasPersonalOverride ? (
          <Button
            variant="quiet"
            disabled={busy}
            onClick={onReset}
            data-testid="user-llm-clear"
          >
            {t("恢复实验室默认", "Use lab default")}
          </Button>
        ) : null}
        <Button
          variant="ghost"
          disabled={busy}
          onClick={onSave}
          data-testid="user-llm-save"
        >
          {busy ? t("正在保存…", "Saving...") : t("保存 API 覆盖", "Save API override")}
        </Button>
      </div>
    </div>
  );
}
