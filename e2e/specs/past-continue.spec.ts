import { test, expect } from "../fixtures";
import { agentRequest, runAgent, transcript } from "../scripted";

test("continuing a past conversation archives the current one", async ({ tab, project }) => {
  const id = project.id;
  await runAgent(tab, id, "reply", "What does a label do?");
  const { archived } = await agentRequest(tab, id, "reset", {});
  await runAgent(tab, id, "reply", "Now the methods section");
  const result = await agentRequest(tab, id, "archives/" + archived + "/continue", {});
  expect(result.remembered).toBe(true);
  await tab.reload();
  const items = await transcript(tab, id);
  expect(items.filter(i => i.kind === "user").map(i => i.text)).toEqual(["What does a label do?"]);
  expect(items.at(-1)?.text).toContain("Continued");
  const { archives } = await agentRequest(tab, id, "archives");
  expect(archives).toHaveLength(1);
  expect(archives[0].conversation).toBe("Now the methods section");
});

test("renaming and deleting an archive leaves the live conversation intact", async ({ tab, project }) => {
  const id = project.id;
  await runAgent(tab, id, "reply", "Draft");
  const { archived } = await agentRequest(tab, id, "reset", {});
  const current = await runAgent(tab, id, "reply", "A second draft");
  const title = "Chapter three figures";
  const path = "archives/" + archived;
  await agentRequest(tab, id, path + "/rename", { title });
  expect((await agentRequest(tab, id, "archives")).archives[0]).toMatchObject({ conversation: title, named: true });
  const url = new URL("/api/projects/" + id + "/agent/" + path, tab.url());
  expect((await tab.request.delete(url.href)).ok()).toBe(true);
  expect((await agentRequest(tab, id, "archives")).archives).toEqual([]);
  expect(await transcript(tab, id)).toEqual(current);
});

test("a live conversation has an automatic name and remembers a manual one", async ({ tab, project }) => {
  const id = project.id;
  await runAgent(tab, id, "reply", "Revisit the abstract");
  const current = await agentRequest(tab, id, "session");
  expect(current.autoName).toBe("Revisit the abstract");
  await agentRequest(tab, id, "session", { name: "Abstract" });
  await tab.reload();
  expect((await agentRequest(tab, id, "session")).sessionName).toBe(current.folderName + ": Abstract");
});
