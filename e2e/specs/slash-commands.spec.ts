import { test, expect, openFolders } from "../fixtures";
import { readFileSync } from "node:fs";
import { join } from "node:path";

test("sending a project command fills the CLI without submitting it", async ({ tab }) => {
  await tab.getByTestId("context-open").click();
  await tab.getByTestId("prompt-run-review-friendly").click();
  const terminal = tab.getByTestId("chat-cli-terminal");
  await expect(terminal.locator(".xterm-rows")).toContainText("/review-friendly");
  await expect(terminal.locator(".xterm-rows")).not.toContainText("Received");
  await expect(terminal.locator("textarea")).toBeFocused();
  await tab.keyboard.type(" the abstract only");
  await tab.keyboard.press("Enter");
  await expect(terminal.locator(".xterm-rows")).toContainText("Received /review-friendly the abstract only");
});

test("copying a built-in command gives the project an editable override", async ({ tab, project }) => {
  await tab.getByTestId("context-open").click();
  const list = tab.getByTestId("prompts-list");
  for (const name of ["fix-build", "missing-citations", "review-critical", "review-friendly", "revise"]) {
    await expect(list.getByTestId("prompt-run-" + name)).toBeVisible();
  }
  const friendly = list.getByTestId("prompt-entry").filter({ hasText: "/review-friendly" });
  await expect(friendly).toHaveAttribute("data-source", "builtin");
  await friendly.getByTestId("prompt-copy").click();
  await expect(friendly).toHaveAttribute("data-source", "project");
  await expect(friendly.getByTestId("prompt-copy")).toHaveCount(0);
  const file = "prompts/review-friendly.md";
  expect(readFileSync(join(project.root, file), "utf8")).toContain("mentor");
  await openFolders(tab, file);
  await expect(tab.locator('[role="tree"] [data-path="prompts/review-friendly.md"]')).toBeVisible();
});
