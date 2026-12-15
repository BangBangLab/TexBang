import { act, type ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import api, { type HarnessesResponse } from "../api";
import { applyLocale } from "../i18n";
import { mount } from "../ui/mount";
import AgentSheet from "./AgentSheet";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const SAMPLE_HARNESSES: HarnessesResponse = {
  harnesses: [
    {
      id: "codex", name: "CodeX", kind: "cli", installed: true, version: "0.175.0",
      supportsAccount: true, supportsApiKey: true, accountLoggedIn: true, accountLabel: "ChatGPT", reason: "",
      authMode: "account", hasApiKey: false, keyTail: "", baseUrl: "", model: "",
      defaultBaseUrl: "", defaultModel: "", ready: true,
    },
    {
      id: "agy", name: "Agy", kind: "cli", installed: true, version: "1.5.27",
      supportsAccount: true, supportsApiKey: false, accountLoggedIn: false, accountLabel: "", reason: "",
      authMode: "account", hasApiKey: false, keyTail: "", baseUrl: "", model: "",
      defaultBaseUrl: "", defaultModel: "", ready: false,
    },
    {
      id: "claude", name: "Claude Code", kind: "cli", installed: true, version: "2.1.337",
      supportsAccount: true, supportsApiKey: true, accountLoggedIn: true, accountLabel: "user@lab", reason: "",
      authMode: "account", hasApiKey: false, keyTail: "", baseUrl: "", model: "",
      defaultBaseUrl: "", defaultModel: "", ready: true,
    },
    {
      id: "dsh", name: "DSH", kind: "cli", installed: true, version: "0.2.2-rc.5",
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
  ],
  activeProvider: "codex",
  activeAuthMode: "account",
  activeSource: "personal",
  hasPersonalSelection: true,
  canManageAccounts: true,
  canManageGlobal: true,
  status: { provider: "codex", ready: true, authMode: "account" },
};

let view: ReturnType<typeof mount> | undefined;

async function render(node: ReactElement) {
  view = mount(node);
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

async function click(el: HTMLElement) {
  await act(async () => {
    el.click();
    await Promise.resolve();
  });
}

async function setInputValue(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
  await act(async () => {
    setter?.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await Promise.resolve();
  });
}

describe("AgentSheet CLI-only harness chooser", () => {
  beforeEach(() => {
    applyLocale("zh-CN");
    vi.spyOn(api, "harnesses").mockResolvedValue(SAMPLE_HARNESSES);
    vi.spyOn(api, "selectAgent").mockResolvedValue(SAMPLE_HARNESSES);
  });

  afterEach(() => {
    view?.unmount();
    view = undefined;
    vi.restoreAllMocks();
  });

  test("renders exactly four CLI harnesses plus No agent with brand logos and zero Bang Harness", async () => {
    await render(
      <AgentSheet standing={{ provider: "codex", ready: true }} onDone={vi.fn()} onClose={vi.fn()} />,
    );

    const radios = Array.from(document.querySelectorAll<HTMLElement>('[role="radio"]'));
    expect(radios.map((r) => r.getAttribute("data-choice"))).toEqual([
      "codex",
      "agy",
      "claude",
      "dsh",
      "none",
    ]);

    for (const id of ["codex", "agy", "claude", "dsh", "none"]) {
      const icon = document.querySelector(`.nx-harness-icon[data-harness="${id}"] svg`);
      expect(icon).not.toBeNull();
    }

    expect(document.querySelector('[data-testid="agent-openai"]')).toBeNull();
    expect(document.body.textContent).not.toContain("Bang Harness");
  });

  test("enforces auth modes and never uses type=password or <form> for API keys", async () => {
    await render(
      <AgentSheet standing={{ provider: "codex", ready: true }} onDone={vi.fn()} onClose={vi.fn()} />,
    );

    expect(document.querySelector("form")).toBeNull();

    // CodeX switches cleanly to API key mode with masked text input (anti-Chrome-password-save).
    await click(document.querySelector<HTMLElement>('[data-testid="codex-mode-apikey"]')!);
    const codexKey = document.querySelector<HTMLInputElement>('[data-testid="codex-key"]')!;
    expect(codexKey.type).toBe("text");
    expect(codexKey.className).toContain("nx-secret-input");
    expect(codexKey.getAttribute("autocomplete")).toBe("off");
    expect(codexKey.getAttribute("data-form-type")).toBe("other");

    // Agy is account-only: has sign-in button and no API key field.
    await click(document.querySelector<HTMLElement>('[data-testid="agent-agy"]')!);
    expect(document.querySelector<HTMLElement>('[data-testid="agy-sign-in"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="agy-key"]')).toBeNull();
    expect(document.querySelector('[data-testid="agy-mode-apikey"]')).toBeNull();

    // DSH is key-only: has masked key field and no account sign-in button.
    await click(document.querySelector<HTMLElement>('[data-testid="agent-dsh"]')!);
    const dshKey = document.querySelector<HTMLInputElement>('[data-testid="dsh-key"]')!;
    expect(dshKey.type).toBe("text");
    expect(dshKey.className).toContain("nx-secret-input");
    expect(document.querySelector('[data-testid="dsh-sign-in"]')).toBeNull();

    // Submitting a CodeX key calls api.selectAgent with authMode=api_key.
    await click(document.querySelector<HTMLElement>('[data-testid="agent-codex"]')!);
    await click(document.querySelector<HTMLElement>('[data-testid="codex-mode-apikey"]')!);
    await setInputValue(document.querySelector<HTMLInputElement>('[data-testid="codex-key"]')!, "sk-custom-key");
    await setInputValue(
      document.querySelector<HTMLInputElement>('[data-testid="codex-base-url"]')!,
      "https://relay.example/v1",
    );
    await click(document.querySelector<HTMLElement>('[data-testid="agent-confirm"]')!);
    expect(api.selectAgent).toHaveBeenCalledWith(
      expect.objectContaining({
        provider: "codex",
        authMode: "api_key",
        apiKey: "sk-custom-key",
        baseUrl: "https://relay.example/v1",
      }),
    );
  });

  test("add mode hides No agent, skips selectAgent when credentials are untouched, and passes provider to onDone", async () => {
    const onDone = vi.fn();
    await render(
      <AgentSheet
        standing={{ provider: "claude", ready: true }}
        mode="add"
        onDone={onDone}
        onClose={vi.fn()}
      />,
    );

    const choices = Array.from(document.querySelectorAll('[role="radio"]')).map((el) =>
      el.getAttribute("data-choice"),
    );
    expect(choices).toEqual(["codex", "agy", "claude", "dsh"]);
    expect(document.querySelector('[data-testid="agent-none"]')).toBeNull();

    await click(document.querySelector<HTMLElement>('[data-testid="agent-codex"]')!);
    await click(document.querySelector<HTMLElement>('[data-testid="agent-confirm"]')!);
    expect(api.selectAgent).not.toHaveBeenCalled();
    expect(onDone).toHaveBeenCalledWith("codex");
  });

  test("add mode saves edited credentials with credentialsOnly=true without altering global default", async () => {
    const onDone = vi.fn();
    await render(
      <AgentSheet
        standing={{ provider: "claude", ready: true }}
        mode="add"
        onDone={onDone}
        onClose={vi.fn()}
      />,
    );

    await click(document.querySelector<HTMLElement>('[data-testid="agent-dsh"]')!);
    await setInputValue(document.querySelector<HTMLInputElement>('[data-testid="dsh-key"]')!, "sk-dsh-new");
    await click(document.querySelector<HTMLElement>('[data-testid="agent-confirm"]')!);

    expect(api.selectAgent).toHaveBeenCalledWith(
      expect.objectContaining({
        provider: "dsh",
        authMode: "api_key",
        apiKey: "sk-dsh-new",
        credentialsOnly: true,
      }),
    );
    expect(onDone).toHaveBeenCalledWith("dsh");
  });
});
