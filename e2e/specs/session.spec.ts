import { test, expect } from "../fixtures";
import { agentRequest, agentStream, runAgent, transcript } from "../scripted";

test("the session reports context usage and both plan limits", async ({ tab, project }) => {
  await runAgent(tab, project.id, "session", "Put the fits side by side.");
  const state = await agentRequest(tab, project.id, "session");
  expect(state.context.percentage).toBe(14);
  expect(state.limits).toMatchObject([
    { type: "five_hour", utilization: 0.42 },
    { type: "seven_day", utilization: 0.18 },
  ]);
});

test("the compaction record survives a reload", async ({ tab, project }) => {
  await runAgent(tab, project.id, "session", "Put the fits side by side.");
  await tab.reload();
  const items = await transcript(tab, project.id);
  expect(items.filter(i => i.kind === "compacted")).toMatchObject([{ beforePercent: 61, afterPercent: 14 }]);
});

test("remote control on the offline session announces its state and switches off", async ({ tab, project }) => {
  const state = await agentRequest(tab, project.id, "session", { name: "Chapter three", remote: true });
  expect(state.remote).toMatchObject({ enabled: true, state: "connected" });
  expect(state.sessionName).toContain("Chapter three");
  const after = await agentRequest(tab, project.id, "session", { remote: false });
  expect(after.remote).toEqual({ enabled: false, state: "off", url: "" });
});

test("a remote refusal keeps the operation and its reason", async ({ tab, project }) => {
  const items = await runAgent(tab, project.id, "session-remote", "Edit it.");
  expect(items.find(item => item.kind === "refused")).toMatchObject({
    tool: "Bash", detail: "latexmk -C", headline: "Run a shell command",
  });
});

test("changing mode does not forget the session name", async ({ tab, project }) => {
  await agentRequest(tab, project.id, "session", { name: "Fitting" });
  for (const mode of ["project", "all", "ask"]) {
    const result = await agentRequest(tab, project.id, "mode", { mode });
    expect(result.auto).toBe(mode !== "ask");
    expect((await agentRequest(tab, project.id, "session")).name).toBe("Fitting");
  }
});

test.describe("installation settings", () => {
  test.use({ ownServer: true });
  test("a valid compaction threshold persists and a bad value cannot replace it", async ({ app, tab }) => {
    const set = (percent: number) => tab.request.post(app.base + "/api/agent/compact", { data: { percent } });
    expect(await (await set(70)).json()).toMatchObject({ compactPercent: 70 });
    expect((await set(120)).ok()).toBe(false);
    const state = await tab.request.get(app.base + "/api/agent/status");
    expect((await state.json()).compactPercent).toBe(70);
  });
});

test("a published page opens from its authenticated address in a separate tab", async ({ tab, app, project }) => {
  const stream = await agentStream(tab, project.id);
  await runAgent(tab, project.id, "page", "Publish a table.");
  const page = await stream.wait("page");
  await stream.close();
  expect(page.name).toBe("three-fits");
  const base = app.base + "/api/projects/" + project.id + "/pages";
  expect((await (await tab.request.get(base)).json()).pages).toMatchObject([{ name: "three-fits" }]);
  const reader = await tab.context().newPage();
  await reader.goto(base + "/three-fits");
  await expect(reader.getByRole("table")).toContainText("Hexane");
  await expect(reader.getByRole("table")).toContainText("182");
  await reader.close();
});

test("the CLI stays usable while an independent session turn streams", async ({ tab, project }) => {
  const stream = await agentStream(tab, project.id);
  const turn = runAgent(tab, project.id, "working", "Read the theory chapter.");
  await stream.wait("tool_use");
  const terminal = tab.getByTestId("chat-cli-terminal");
  await terminal.locator(".xterm-screen").click();
  await tab.keyboard.type("separate input");
  await tab.keyboard.press("Enter");
  await expect(terminal.locator(".xterm-rows")).toContainText("Received separate input");
  const items = await turn;
  expect(items.some(i => i.text === "Read it.")).toBe(true);
  expect(JSON.stringify(items)).not.toContain("separate input");
  await stream.close();
});
