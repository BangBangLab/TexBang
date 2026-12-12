import { expect, test } from "vitest";
import { DEFAULT_WIDTHS, resizeStep } from "./pane-resize";

test("a divider keeps other panes and stores the split as a fraction", () => {
  const rail = resizeStep("rail", DEFAULT_WIDTHS, 1000, 320);
  const chat = resizeStep("chat", rail, 1000, 480);
  expect(resizeStep("split", chat, 1000, 550)).toEqual({ rail: 320, chat: 480, editor: 0.55 });
  expect(DEFAULT_WIDTHS.editor).toBe(0.5);
  expect(resizeStep("split", chat, 0, 550)).toBe(chat);
});
