import { useCallback, useEffect, useState } from "react";
import { Button } from "../ui/Button";
import { Field } from "../ui/controls";
import { labApi, type UserLlmState } from "./api";

/** Per-user LLM API key and endpoint override rendered inside AccessCard in lab mode. */
export default function UserLlmCard() {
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
      ? "Personal API override"
      : data.effective.source === "lab"
        ? "Lab LLM gateway"
        : "Server default";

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
      setNotice("Personal LLM settings saved.");
    } catch (err: any) {
      setError(err?.message || "Could not save personal LLM settings.");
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
      setNotice("Reverted to lab LLM gateway.");
    } catch (err: any) {
      setError(err?.message || "Could not clear personal LLM override.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-3 border-t border-surface-3 pt-2.5" data-testid="user-llm-card">
      <div className="nx-section-label">Personal Web Agent API (optional)</div>
      <p className="t-micro mb-2 text-ink-3">
        Active source: <span className="text-ink-2">{sourceLabel}</span>
        {data.effective.model ? ` (${data.effective.model})` : ""}. Override with your own
        OpenAI-compatible endpoint or key; your key is never shared with other lab members.
      </p>

      <div className="flex flex-col gap-1.5">
        <Field
          value={baseUrl}
          onChange={(e) => setBaseUrl(e.target.value)}
          placeholder="Base URL (optional, e.g. https://api.openai.com/v1)"
          aria-label="Personal LLM base URL"
          frameClassName="w-full"
          data-testid="user-llm-base-url"
        />
        <Field
          value={model}
          onChange={(e) => setModel(e.target.value)}
          placeholder="Model (e.g. gpt-4o)"
          aria-label="Personal LLM model"
          frameClassName="w-full"
          data-testid="user-llm-model"
        />
        <Field
          type="password"
          value={apiKey}
          onChange={(e) => setApiKey(e.target.value)}
          placeholder={
            data.personal.hasApiKey
              ? `Saved key ending in ${data.personal.keyTail || "****"} (leave blank to keep)`
              : "Personal API key (sk-...)"
          }
          aria-label="Personal LLM API key"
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
            Use lab default
          </Button>
        ) : null}
        <Button
          variant="ghost"
          disabled={busy}
          onClick={onSave}
          data-testid="user-llm-save"
        >
          {busy ? "Saving..." : "Save API override"}
        </Button>
      </div>
    </div>
  );
}
