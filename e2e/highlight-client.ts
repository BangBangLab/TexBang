import { expect, type Page } from "@playwright/test";

/** Exercise the same plain-text tool responses that a Harness consumes. */
export async function highlightClient(page: Page, projectId: string) {
  const base = new URL("/api/projects/" + projectId, page.url()).href;
  const token = (await (await page.request.post(base + "/agent-tokens", {
    data: { agentName: "Highlights", scopes: ["read", "write"] },
  })).json()).token;
  return async (name: string, args = {}) => {
    const rpc = await page.request.post(new URL("/api/mcp/" + projectId, page.url()).href, {
      headers: { Authorization: "Bearer " + token },
      data: { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "texbang_" + name, arguments: args } },
    });
    const result = (await rpc.json()).result;
    expect(result.isError, JSON.stringify(result)).toBe(false);
    return JSON.parse(result.content[0].text);
  };
}

export async function selectSource(page: Page, text: string) {
  // Use visible text, not the internal editor selection or highlight API.
  const line = page.locator(".cm-content .cm-line").filter({ hasText: text }).first();
  const rect = await line.evaluate((node, text) => {
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    const start = node.textContent!.indexOf(text);
    const range = document.createRange();
    let offset = 0;
    while (walker.nextNode()) {
      const n = walker.currentNode;
      const end = offset + n.textContent!.length;
      if (offset <= start && start < end) range.setStart(n, start-offset);
      if (start+text.length <= end) {
        range.setEnd(n, start+text.length-offset);
        break;
      }
      offset = end;
    }
    const r = range.getBoundingClientRect();
    return { x: r.left+1, y: r.top + r.height/2, right: r.right-1 };
  }, text);
  await page.mouse.move(rect.x, rect.y);
  await page.mouse.down();
  await page.mouse.move(rect.right, rect.y, { steps: 8 });
  await page.mouse.up();
}
