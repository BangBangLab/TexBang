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
