// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import api, { type AgentWindowsResponse } from "../../api";
import { applyLocale, DEFAULT_LOCALE } from "../../i18n";
import { set } from "../../store";
import { mount } from "../../ui/mount";
import Chat, { type ChatHandle } from "../Chat";
import type { ComposerHandle } from "./Composer";
import HarnessGui from "./HarnessGui";
import type { Outgoing, Snapshot } from "./state";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const sockets: Socket[] = [];
class Socket {
  static OPEN = 1;
  readyState = Socket.OPEN;
  sent: Outgoing[] = [];
  onmessage?: (event: { data: string }) => void;
  onclose?: (event: { code: number }) => void;
  constructor(readonly url: string) {
    sockets.push(this);
  }
  send(raw: string) {
    this.sent.push(JSON.parse(raw));
  }
  close(code = 1000) {
    this.readyState = 3;
    this.onclose?.({ code });
  }
  receive(...events: unknown[]) {
    act(() => { for (const event of events) this.onmessage?.({ data: JSON.stringify(event) }); });
  }
}
const snapshot: Snapshot = {
  type: "snapshot", ready: true, busy: false, model: "fast", events: [],
  mode: "auto", effort: "medium", efforts: ["low", "medium", "high"], switching: false,
  models: [{ id: "fast", name: "Fast" }, { id: "slow", name: "Slow" }],
  commands: [{ name: "review", description: "Review" }, { name: "fix", description: "Fix" }],
};

let page: ReturnType<typeof mount>;
let handle: ComposerHandle | null;
function view(width = 320, hidden = false) {
  return (
    <div style={{ width }} hidden={hidden}>
      <HarnessGui projectId="p1" windowId="w 1" label="CodeX" revision={0}
        onReconnect={() => {}} onConfigure={() => {}}
        handleRef={(h) => { handle = h; }} />
    </div>
  );
}
const find = <T extends HTMLElement = HTMLButtonElement>(name: string) =>
  document.querySelector<T>(`[data-testid="gui-${name}"]`)!;
const prompt = () => find<HTMLTextAreaElement>("prompt");
const click = (name: string) => act(() => find(name).click());
function type(text: string, control: HTMLTextAreaElement | HTMLInputElement = prompt()) {
  const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(control), "value")!.set!;
  act(() => {
    setter.call(control, text);
    control.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
function key(key: string, init: KeyboardEventInit = {}) {
  act(() => { prompt().dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, ...init })); });
}

beforeEach(() => {
  sockets.length = 0;
  vi.stubGlobal("WebSocket", Socket);
  applyLocale("en");
});

afterEach(() => {
  page.unmount();
  set({ selected: null, activePath: null, tree: null, projectId: null });
  applyLocale(DEFAULT_LOCALE);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("GUI agent window", () => {
  beforeEach(() => {
    page = mount(view());
    sockets[0].receive(snapshot);
  });

  test("keeps one socket, input and draft while resizing, hiding or changing locale", () => {
    expect(sockets[0].url).toMatch(/\/api\/projects\/p1\/agent\/gui\?windowId=w\+1$/);
    const input = prompt();
    expect(document.activeElement).not.toBe(input);
    act(() => { handle?.write("draft"); handle?.focus(); });
    expect(document.activeElement).toBe(input);
    page.rerender(view(1280, true));
    act(() => applyLocale("zh-CN"));
    page.rerender(view(256));
    expect(prompt()).toBe(input);
    expect(prompt().value).toBe("draft");
    expect(sockets).toHaveLength(1);
    expect(sockets[0].sent).toEqual([]);
  });

  test("IME and Shift+Enter never submit, and old identical prompts cannot erase a rejected draft", () => {
    const user = { type: "user", text: "你好" };
    sockets[0].receive(user, { type: "done", status: "completed" });
    type("你好");
    key("Enter", { isComposing: true });
    key("Enter", { shiftKey: true });
    expect(sockets[0].sent).toEqual([]);
    key("Enter");
    expect(sockets[0].sent).toEqual([{ type: "prompt", text: "你好", attachments: [] }]);
    expect(prompt().readOnly).toBe(true);
    sockets[0].receive({ type: "error", message: "Wait" });
    expect(prompt().readOnly).toBe(false);
    expect(prompt().value).toBe("你好");
    click("send");
    expect(prompt().readOnly).toBe(true);
    sockets[0].receive(user, { type: "started" });
    expect(prompt().value).toBe("");
    click("stop");
    expect(sockets[0].sent.at(-1)).toEqual({ type: "cancel" });
    sockets[0].receive({ type: "done", status: "interrupted" });
    click("sessions");
    click("fresh");
    expect(sockets[0].sent.at(-1)).toEqual({ type: "new" });
    sockets[0].receive({ type: "reset" });
    expect(find("user")).toBeNull();
    expect(find("send").disabled).toBe(true);
  });

  test("the summary plus keeps the composer and draft and waits for the new thread", () => {
    const input = prompt();
    type("Next chapter");
    click("new");
    expect(document.activeElement).toBe(input);
    expect(sockets[0].sent).toEqual([]);
    sockets[0].receive({ type: "user", text: "First" }, { type: "started" });
    expect(find("new").disabled).toBe(true);
    sockets[0].receive({ type: "done", status: "completed" });
    click("new");
    click("new");
    key("Enter");
    expect(sockets[0].sent).toEqual([{ type: "new" }]);
    sockets[0].receive({ type: "reset" }, snapshot);
    expect(sockets).toHaveLength(1);
    expect(prompt()).toBe(input);
    expect(prompt().value).toBe("Next chapter");
    expect(find("send").disabled).toBe(false);
  });

  test("model changes and command completion use the agent catalogue, references capture the chosen source", () => {
    click("model");
    act(() => {
      find("model-menu").querySelectorAll("button")[1].click();
      set({ selected: { path: "main.tex", fromLine: 2, toLine: 3, text: "intro" } });
    });
    expect(sockets[0].sent).toEqual([{ type: "model", model: "slow" }]);
    expect(find("model").disabled).toBe(true);
    sockets[0].receive({ ...snapshot, type: "models", model: "slow" });
    type("/");
    key("ArrowDown");
    key("Tab");
    expect(prompt().value).toBe("/fix ");
    click("add");
    click("reference");
    act(() => set({ selected: null }));
    click("send");
    expect(sockets[0].sent.at(-1)).toEqual({
      type: "prompt", text: "/fix\n\nmain.tex:2-3\nintro", attachments: [],
    });
  });

  test("settings wait for confirmation and never send a draft with a rejected setting", () => {
    type("draft");
    expect(find("mode").textContent).toBe("Auto");
    click("mode");
    const items = find("mode-menu").querySelectorAll("button");
    expect(items[0].getAttribute("aria-checked")).toBe("true");
    act(() => items[1].click());
    expect(sockets[0].sent.at(-1)).toEqual({ type: "mode", mode: "ask" });
    expect(find("mode").textContent).toBe("Auto");
    expect(find("send").disabled).toBe(true);
    expect(document.activeElement).toBe(prompt());
    find("sessions").focus();
    sockets[0].receive({ ...snapshot, type: "models", mode: "ask" });
    expect(find("mode").textContent).toBe("Ask");
    expect(document.activeElement).toBe(find("sessions"));
    click("effort");
    act(() => find("effort-menu").querySelectorAll("button")[2].click());
    expect(sockets[0].sent.at(-1)).toEqual({ type: "effort", effort: "high" });
    expect(document.activeElement).toBe(prompt());
    key("Enter");
    expect(sockets[0].sent).toHaveLength(2);
    sockets[0].receive({ type: "error", message: "Unavailable" });
    expect(find("send").disabled).toBe(false);
    expect(prompt().value).toBe("draft");
    expect(find("effort").textContent).toBe("Medium");
    sockets[0].receive({ ...snapshot, model: "slow", effort: "", efforts: [] });
    expect(find("effort")).toBeNull();
    expect(find("model").textContent).toBe("Slow");
  });

  test("a catalogue without a reported selection shows a readable default", () => {
    sockets[0].receive({ ...snapshot, model: "", effort: "" });
    expect(find("model").textContent).toBe("Default");
    expect(find("effort").textContent).toBe("Default");
    click("model");
    expect(find("model-menu").querySelector('[aria-checked="true"]')).toBeNull();
    expect(sockets[0].sent).toEqual([]);
  });

  test("a file alone can be sent after upload using only its project-relative path", async () => {
    const path = ".nexttex/attachments/pic.png";
    vi.spyOn(api, "attach").mockResolvedValue({ path, absPath: "/secret/pic.png", name: "pic.png", bytes: 1 });
    const input = page.container.querySelector<HTMLInputElement>('input[type="file"]')!;
    const file = new File(["x"], "pic.png", { type: "image/png" });
    Object.defineProperty(input, "files", { value: [file] });
    await act(async () => { input.dispatchEvent(new Event("change", { bubbles: true })); });
    expect(api.attach).toHaveBeenCalledWith("p1", file);
    click("send");
    expect(sockets[0].sent).toEqual([{ type: "prompt", text: "", attachments: [path] }]);
  });

  test("renders streamed Markdown, expandable tools and patches", () => {
    sockets[0].receive(
      { type: "text", text: "**New" }, { type: "text", text: " draft**" },
      { type: "tool", id: "t", status: "running", name: "Edit", detail: "editor" },
      { type: "tool", id: "t", status: "completed", output: "ok" },
      { type: "diff", diff: "@@ -1 +1 @@\n-first\n+second", path: "main.tex" },
    );
    expect(find("response").querySelector("strong")?.textContent).toBe("New draft");
    expect(find("tool").dataset.status).toBe("completed");
    act(() => find("tool").querySelector("button")!.click());
    expect(find("tool").textContent).toContain("ok");
    act(() => find("diff").querySelector("button")!.click());
    expect(find("patch").querySelector(".nx-patch-add")?.textContent).toBe("+second");
  });

  test("a live run counts calls once and keeps the inspected output through later updates", () => {
    const first = { type: "tool", id: "a", status: "running", name: "Command", detail: "ls" };
    const second = { ...first, id: "b", name: "run_command", detail: "pwd" };
    sockets[0].receive({ type: "started" }, first);
    expect(find("tool-summary")).toBeNull();
    act(() => find("tool").querySelector("button")!.click());
    sockets[0].receive(second, { ...first, status: "completed", output: "paper.tex" });
    expect(find("tool-summary").textContent).toBe("Running 2 commands");
    expect(find("tool-summary").getAttribute("aria-expanded")).toBe("true");
    expect(find("tool").textContent).toContain("paper.tex");
    click("tool-summary");
    sockets[0].receive({ ...second, id: "c" }, { ...second, status: "completed" });
    act(() => applyLocale("zh-CN"));
    expect(find("tool-summary").textContent).toBe("正在执行 3 条命令");
    expect(find("tool")).toBeNull();
    sockets[0].receive({ type: "done", status: "interrupted" });
    expect(find("tool-summary").textContent).toContain("1 项未完成");
    click("tool-summary");
    expect(find("log").querySelectorAll('[data-testid="gui-tool"]')).toHaveLength(3);
    expect(find("tool").textContent).toContain("paper.tex");
    expect(find("log").querySelector('[data-status="failed"]')?.textContent).toContain("pwd");
  });

  test("patches stay with their calls and prose, errors and turn boundaries separate groups", () => {
    const edit = { type: "tool", id: "a", status: "completed", name: "Edit", path: "a.tex", detail: "" };
    const command = { type: "tool", id: "b", status: "completed", name: "Bash", detail: "pwd" };
    const unknown = { ...command, name: "Custom", path: "notes.tex" };
    sockets[0].receive(
      { ...edit, paths: ["a.tex", "b.tex"] },
      { type: "diff", id: "a", diff: "@@ -1 +1 @@\n-before\n+after", path: "a.tex" },
      { ...edit, id: "c", name: "write_to_file", path: undefined },
      { type: "diff", id: "c", diff: "+heading", path: "b.tex" },
      { type: "text", text: "\n" }, command,
      { type: "text", text: "Next" }, { ...unknown, id: "d" }, { ...unknown, id: "e" },
      { type: "error", message: "Expired" }, { ...command, id: "f" },
      { type: "done", status: "completed" }, command,
      { type: "user", text: "Another turn" }, edit,
    );
    const summaries = find("log").querySelectorAll('[data-testid="gui-tool-summary"]');
    expect(Array.from(summaries, (el) => el.textContent)).toEqual([
      "Edited 2 files · Ran 1 command", "Made 2 tool calls",
    ]);
    expect(find("log").querySelectorAll('[data-testid="gui-tool"]')).toHaveLength(3);
    expect(find("diff")).toBeNull();
    click("tool-summary");
    act(() => find("diff").querySelector("button")!.click());
    expect(find("patch").textContent).toContain("+after");
    expect(summaries[1].getAttribute("aria-expanded")).toBe("false");
  });

  test("approvals and structured questions wait for server acknowledgement", () => {
    sockets[0].receive({ type: "started" }, { type: "permission", id: "p", title: "Edit?", detail: "main.tex" });
    click("allow");
    expect(sockets[0].sent.at(-1)).toEqual({ type: "answer", id: "p", value: "allow" });
    expect(find("request")).toBeTruthy();
    sockets[0].receive({ type: "answered", id: "p" }, {
      type: "question", id: "q", questions: [
        { id: "constructor", question: "Which?", options: ["Short"] },
        { id: "__proto__", question: "Why?", options: [] },
      ],
    });
    act(() => find("request").querySelector<HTMLButtonElement>(".nx-gui-option")!.click());
    expect(find("answer").disabled).toBe(true);
    type("Clarity", find("request").querySelectorAll("input")[1]);
    click("answer");
    expect(sockets[0].sent.at(-1)).toEqual({
      type: "answer", id: "q", value: "allow", answers: { constructor: "Short", ["__proto__"]: "Clarity" },
    });
    sockets[0].receive({ type: "answered", id: "q" });
    expect(find("request")).toBeNull();
  });

  test("multiple-choice forms support toggling options and adding a custom answer", () => {
    sockets[0].receive({
      type: "question", id: "q", questions: [
        { id: "x", question: "Styles?", options: ["Short", "Formal", "Active"], multiSelect: true },
      ],
    });
    const options = find("request").querySelectorAll<HTMLButtonElement>(".nx-gui-option");
    for (const index of [0, 1, 2, 1]) act(() => options[index].click());
    expect(options[1].getAttribute("aria-pressed")).toBe("false");
    type("Clear", find<HTMLInputElement>("reply"));
    click("answer");
    expect(sockets[0].sent.at(-1)).toEqual({
      type: "answer", id: "q", value: "allow", answers: { x: JSON.stringify(["Short", "Active", "Clear"]) },
    });
  });

  test("reconnect replaces replay without resending, revocation clears rows and stops retrying", () => {
    vi.useFakeTimers();
    type("draft");
    click("send");
    act(() => sockets[0].close(1006));
    expect(prompt().value).toBe("draft");
    act(() => vi.advanceTimersByTime(900));
    expect(sockets).toHaveLength(2);
    sockets[1].receive({ ...snapshot, events: [{ type: "user", text: "other client" }] });
    expect(find("user").textContent).toBe("other client");
    expect(sockets[1].sent).toEqual([]);
    expect(prompt().value).toBe("draft");
    act(() => sockets[1].close(4403));
    act(() => vi.advanceTimersByTime(30000));
    expect(sockets).toHaveLength(2);
    expect(find("user")).toBeNull();
    expect(find("reconnect")).toBeNull();
  });
});

test("an editor hand-off while loading reaches only the active window and survives tab changes", async () => {
  set({ projectId: "handoff" });
  let resolve!: (response: AgentWindowsResponse) => void;
  vi.spyOn(api, "agentWindows").mockReturnValue(new Promise((done) => { resolve = done; }));
  let agent: ChatHandle | null = null;
  page = mount(<Chat handleRef={(value) => { agent = value; }} />);
  act(() => agent?.seed("Check the introduction."));
  const common = { seq: 1, dshSlot: "", running: false, createdAt: 1, guiAvailable: true };
  await act(async () => {
    resolve({
      maxWindows: 4,
      windows: [{ ...common, id: "one", provider: "codex" }, { ...common, id: "two", provider: "agy" }],
    });
    await vi.dynamicImportSettled();
  });
  expect(sockets).toHaveLength(2);
  const active = () => page.container.querySelector<HTMLTextAreaElement>('[data-testid="chat-gui-host"] textarea')!;
  const first = active();
  expect(first.value).toBe("Check the introduction.");
  const switchTo = (tab: number) => act(() =>
    page.container.querySelector<HTMLButtonElement>(`[data-testid="agent-tab-${tab}"] button`)!.click());
  switchTo(1);
  expect(active().value).toBe("");
  type("second", active());
  switchTo(0);
  expect(active()).toBe(first);
  expect(active().value).toBe("Check the introduction.");
  expect(sockets.every((socket) => socket.readyState === Socket.OPEN && !socket.sent.length)).toBe(true);
});
