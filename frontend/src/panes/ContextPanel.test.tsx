// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { applyLocale, DEFAULT_LOCALE } from "../i18n";
import { mount } from "../ui/mount";
import ContextPanel from "./ContextPanel";
import api from "../api";
import { set } from "../store";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("../api", () => ({
  default: {
    memory: vi.fn(),
    setMemory: vi.fn(),
    context: vi.fn(),
    setContextSummary: vi.fn(),
    syncContext: vi.fn(),
    distill: vi.fn(),
    prompts: vi.fn(),
    copyPrompt: vi.fn(),
    uploadContext: vi.fn(),
    removeContext: vi.fn(),
  },
}));

async function flush(rounds = 6) {
  for (let i = 0; i < rounds; i += 1) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

function setTextarea(el: HTMLTextAreaElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(
    window.HTMLTextAreaElement.prototype,
    "value",
  )?.set;
  setter?.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

describe("ContextPanel cross-harness sync", () => {
  beforeEach(() => {
    applyLocale(DEFAULT_LOCALE);
    vi.clearAllMocks();
    set({
      projectId: "proj-1",
      agent: { provider: "claude", available: true, model: "", mode: "auto", auto: true } as any,
      contextDocs: [
        {
          id: "doc1",
          kind: "style",
          filename: "ieee-guide.pdf",
          note: "",
          pages: 4,
          added: 1,
        },
      ],
      contextStale: ["style"],
      tree: null,
    });
    vi.mocked(api.memory).mockResolvedValue({
      text: "",
      notes: [],
      limit: 8000,
      sync: { agents_md: false, claude_md: false },
    });
    vi.mocked(api.context).mockResolvedValue({
      documents: [],
      stale: ["style"],
      summaries: { style: "", voice: "" },
      sync: { active: false, agents_md: false, claude_md: false },
    });
    vi.mocked(api.prompts).mockResolvedValue({
      prompts: [
        {
          name: "review-friendly",
          said: "review friendly",
          source: "builtin",
          text: "Review kindly.",
          hint: "Review kindly.",
        },
      ],
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  test("saves memory, edits style rules, and pipes distill prompt & commands to CLI terminal", async () => {
    const seeded: string[] = [];
    vi.mocked(api.setMemory).mockResolvedValue({
      text: "- Use SI units",
      notes: ["Use SI units"],
      limit: 8000,
      sync: { active: true, agents_md: true, claude_md: true },
    });
    vi.mocked(api.setContextSummary).mockResolvedValue({
      kind: "style",
      text: "- Two-column IEEE layout",
      stale: [],
      sync: { active: true, agents_md: true, claude_md: true },
    });
    vi.mocked(api.distill).mockResolvedValue({
      started: false,
      mode: "harness",
      prompt: "Read .nexttex/context/extracted/doc1.txt and write .nexttex/context/style.md",
      writes: ".nexttex/context/style.md",
    });

    const view = mount(
      <ContextPanel provider="claude" onSeedTerminal={(text) => seeded.push(text)} />,
    );
    await flush();

    expect(view.container.querySelector('[data-testid="harness-sync-status"]')).not.toBeNull();
    expect(view.container.querySelector('[data-testid="prompt-run-review-friendly"]')).not.toBeNull();

    // Save memory and check synced list updates.
    act(() => {
      (view.container.querySelector('[data-testid="memory-edit"]') as HTMLButtonElement).click();
    });
    const memEditor = view.container.querySelector('[data-testid="memory-editor"]') as HTMLTextAreaElement;
    act(() => {
      setTextarea(memEditor, "- Use SI units");
    });
    act(() => {
      (view.container.querySelector('[data-testid="memory-save"]') as HTMLButtonElement).click();
    });
    await flush();

    expect(api.setMemory).toHaveBeenCalledWith("proj-1", "- Use SI units");
    expect(view.container.querySelector('[data-testid="memory-text"]')?.textContent).toContain("Use SI units");

    // Distill pipes the harness prompt into the CLI terminal while style is stale.
    act(() => {
      (view.container.querySelector('[data-testid="distill-style"]') as HTMLButtonElement).click();
    });
    await flush();
    expect(api.distill).toHaveBeenCalledWith("proj-1", "style");
    expect(seeded[0]).toContain(".nexttex/context/style.md");

    // Edit style rules directly -> saves summary and clears stale marker.
    act(() => {
      (view.container.querySelector('[data-testid="summary-edit-style"]') as HTMLButtonElement).click();
    });
    const sumEditor = view.container.querySelector('[data-testid="summary-editor-style"]') as HTMLTextAreaElement;
    act(() => {
      setTextarea(sumEditor, "- Two-column IEEE layout");
    });
    act(() => {
      (view.container.querySelector('[data-testid="summary-save-style"]') as HTMLButtonElement).click();
    });
    await flush();

    expect(api.setContextSummary).toHaveBeenCalledWith("proj-1", "style", "- Two-column IEEE layout");
    expect(view.container.querySelector('[data-testid="summary-preview-style"]')?.textContent).toContain(
      "Two-column IEEE layout",
    );
    expect(view.container.querySelector('[data-testid="distill-style"]')).toBeNull();

    // Running a prompt sends `/review-friendly` for Claude Code.
    act(() => {
      (view.container.querySelector('[data-testid="prompt-run-review-friendly"]') as HTMLElement).click();
    });
    expect(seeded[1]).toBe("/review-friendly");

    view.unmount();
  });

  test("uses Codex skill syntax and manual sync button", async () => {
    const seeded: string[] = [];
    vi.mocked(api.syncContext).mockResolvedValue({
      instructions: { active: true, agents_md: true, claude_md: true },
      commands: {
        commands: ["review-friendly"],
        written: [],
        removed: [],
        agent_skills_dir: ".agents/skills",
        claude_commands_dir: ".claude/commands",
      },
    });

    const view = mount(
      <ContextPanel provider="codex" onSeedTerminal={(text) => seeded.push(text)} />,
    );
    await flush();

    act(() => {
      (view.container.querySelector('[data-testid="prompt-run-review-friendly"]') as HTMLElement).click();
    });
    expect(seeded[0]).toBe("$review-friendly ");

    act(() => {
      (view.container.querySelector('[data-testid="harness-sync-now"]') as HTMLButtonElement).click();
    });
    await flush();

    expect(api.syncContext).toHaveBeenCalledWith("proj-1");
    expect(view.container.querySelector('[data-testid="context-notice"]')).not.toBeNull();

    view.unmount();
  });
});
