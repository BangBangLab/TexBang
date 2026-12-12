import { test, expect } from "../fixtures";
import { agentStream, runAgent } from "../scripted";

test("an authenticated turn identifies its author and its conversation", async ({ tab, project }) => {
  const stream = await agentStream(tab, project.id);
  const items = await runAgent(tab, project.id, "reply", "Read this.");
  const start = await stream.wait("turn_start");
  expect(start.askedBy).toBe("Lab Admin");
  expect(start.askedById).toBeTruthy();
  expect(start.conversationId).toBeTruthy();
  expect(items.filter(i => i.kind === "user")).toMatchObject([{ text: "Read this." }]);
  expect((await stream.events()).filter(event => event.type === "done")).toHaveLength(1);
  await stream.close();
});
