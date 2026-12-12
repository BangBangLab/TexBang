import { expect, type Page } from "@playwright/test";

/** Use the authenticated browser session for the conversation API. The
 * terminal has its own PTY and never sends prompts to this API. */
export async function agentRequest(page: Page, id: string, route: string, data?: object) {
  const url = new URL(`/api/projects/${id}/agent/${route}`, page.url()).href;
  const result = data === undefined
    ? await page.request.get(url)
    : await page.request.post(url, { data });
  expect(result.ok(), `${route} (${result.status()}): ${await result.text()}`).toBeTruthy();
  return result.json();
}

export function askAgent(page: Page, id: string, script: string, question: string, options = {}) {
  return agentRequest(page, id, "ask", { prompt: `#script:${script}\n${question}`, ...options });
}

/** Capture the authenticated agent events delivered to this particular
 * window, including events that arrive before the POST completes. */
export async function agentStream(page: Page, id: string) {
  const stream = await page.evaluateHandle(async id => {
    const events: Record<string, unknown>[] = [];
    const source = new EventSource(`/api/projects/${id}/events`);
    source.onmessage = ({ data }) => {
      const event = JSON.parse(data);
      if (event.scope === "agent") events.push(event);
    };
    await new Promise<void>((resolve, reject) => {
      source.onopen = () => resolve();
      source.onerror = () => reject(new Error("Could not subscribe to project events"));
    });
    return { source, events };
  }, id);
  const events = () => stream.evaluate(({ events }) => events);
  const wait = async (type: string) => {
    await expect.poll(async () => (await events()).map(event => event.type)).toContain(type);
    return (await events()).find(event => event.type === type)!;
  };
  return { events, wait, close: () => stream.evaluate(({ source }) => source.close()) };
}

export type TranscriptItem = {
  kind: string; id: string; text: string; path: string; before: string; after: string;
  state: string; decision?: string; name?: string; detail?: string;
};

export async function transcript(page: Page, id: string): Promise<TranscriptItem[]> {
  return (await agentRequest(page, id, "transcript")).items;
}

export async function runAgent(page: Page, id: string, script: string, question: string, options = {}) {
  const stream = await agentStream(page, id);
  try {
    await askAgent(page, id, script, question, options);
    await stream.wait("done");
    const events = await stream.events();
    expect(events.filter(event => event.type === "error")).toEqual([]);
    return await transcript(page, id);
  } finally {
    await stream.close();
  }
}

/** Display the actual streamed reply in the app's Markdown viewer. This keeps
 * the link, list, code and math assertions on the renderer used by writers. */
export async function previewReply(page: Page, id: string, script: string, prompt: string) {
  const items = await runAgent(page, id, script, prompt);
  const text = items.filter(item => item.kind === "claude").map(item => item.text).join("\n");
  expect(text.length).toBeGreaterThan(0);
  const url = new URL("/api/projects/" + id + "/file", page.url());
  const written = await page.request.put(url.href, {
    data: { path: "reply.md", text, create: true, compile: false },
  });
  expect(written.ok()).toBe(true);
  await page.locator('[role="tree"] [data-path="reply.md"]').click();
  const view = page.getByTestId("markdown-view");
  await expect(view).toBeVisible();
  return view;
}
