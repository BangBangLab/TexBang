// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import api from "./api";
import { readStored, writeStored } from "./appearance";
import { forget } from "./remember";
import type { KeyLike } from "./actions";
import {
  deleteQuickInput,
  newQuickInput,
  quickInputs,
  readQuickInputShortcut,
  refreshQuickInputs,
  saveQuickInput,
  type QuickInputRule,
} from "./quick-input";

vi.mock("./api", () => ({ default: {
  quickInputs: vi.fn(), saveQuickInput: vi.fn(), deleteQuickInput: vi.fn(), importQuickInputs: vi.fn(),
} }));

const KEY = "nexttex.quick-input";
const chord = (event: Partial<KeyLike>): KeyLike => ({
  code: "KeyY", key: "y", metaKey: false, ctrlKey: false, altKey: false, shiftKey: false, ...event,
});

function marker(name = "Fix") {
  const rule = newQuickInput();
  return { ...rule, name, prefix: { ...rule.prefix, text: "% @FIX: \n% ", ownLine: true } };
}

describe("quick input settings", () => {
  beforeEach(async () => {
    vi.resetAllMocks();
    forget(KEY);
    vi.mocked(api.quickInputs).mockResolvedValue([]);
    await refreshQuickInputs();
  });

  it("sends templates unchanged and uses the server's rule list after each mutation", async () => {
    const first = { ...marker(), command: " \\cf ", showInMenu: true };
    first.suffix = { enabled: false, text: " }", ownLine: true };
    const saved = { ...first, name: "Mark", command: "\\cf" };
    const second = marker("Another browser's rule");
    vi.mocked(api.saveQuickInput).mockResolvedValue([saved, second]);
    await saveQuickInput({ ...first, name: "   Mark   " });
    expect(api.saveQuickInput).toHaveBeenCalledWith(saved);
    expect(quickInputs()).toEqual([saved, second]);
    vi.mocked(api.deleteQuickInput).mockResolvedValue([second]);
    await deleteQuickInput(first.id);
    expect(api.deleteQuickInput).toHaveBeenCalledWith(first.id);
    expect(quickInputs()).toEqual([second]);
    expect(readStored(KEY)).toBeNull();
  });

  it("rejects malformed, empty, duplicate and reserved triggers", async () => {
    const first = { ...marker(), command: "\\cf", shortcut: "Mod-Alt-Shift-Y" };
    vi.mocked(api.quickInputs).mockResolvedValue([first]);
    await refreshQuickInputs();
    await expect(saveQuickInput({ ...marker(), command: "\\cf" })).rejects.toThrow("command is already assigned");
    await expect(saveQuickInput({ ...marker(), shortcut: first.shortcut })).rejects.toThrow("shortcut is already assigned");
    await expect(saveQuickInput({ ...marker(), command: "cf" })).rejects.toThrow("Start the command");
    await expect(saveQuickInput({ ...marker(), shortcut: "Mod-S" })).rejects.toThrow("already used");
    await expect(saveQuickInput({ ...marker(), shortcut: "Mod-C" })).rejects.toThrow("already used");
    await expect(saveQuickInput({ ...marker(), shortcut: "Y" })).rejects.toThrow("Ctrl, Command or Alt");
    await expect(saveQuickInput({ ...marker(), name: " " })).rejects.toThrow("Enter a rule name");
    const empty = { ...newQuickInput(), name: "Empty" };
    await expect(saveQuickInput(empty)).rejects.toThrow("Enter text on an enabled side");
    expect(api.saveQuickInput).not.toHaveBeenCalled();
    expect(quickInputs()).toEqual([first]);
  });

  it("removes legacy storage once the server acknowledges the import", async () => {
    const valid = marker();
    const raw = JSON.stringify([null, { id: "stray" }, valid, valid]);
    writeStored(KEY, raw);
    vi.mocked(api.importQuickInputs).mockRejectedValueOnce(new Error("offline")).mockResolvedValue([valid]);
    await expect(refreshQuickInputs()).rejects.toThrow("offline");
    expect(readStored(KEY)).toBe(raw);
    expect(quickInputs()).toEqual([]);
    await refreshQuickInputs();
    expect(api.importQuickInputs).toHaveBeenLastCalledWith([valid]);
    expect(readStored(KEY)).toBeNull();
    expect(quickInputs()).toEqual([valid]);
  });

  it("loads and saves when browser storage is blocked", async () => {
    const read = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
    try {
      const valid = marker();
      await refreshQuickInputs();
      vi.mocked(api.saveQuickInput).mockResolvedValue([valid]);
      await saveQuickInput(valid);
      expect(quickInputs()).toEqual([valid]);
    } finally {
      read.mockRestore();
    }
    expect(readStored(KEY)).toBeNull();
  });

  it("orders a save behind an outstanding refresh and keeps acknowledged rules on failure", async () => {
    const valid = marker();
    let reply!: (rules: QuickInputRule[]) => void;
    const refresh = new Promise<QuickInputRule[]>((resolve) => { reply = resolve; });
    vi.mocked(api.quickInputs).mockReturnValue(refresh);
    vi.mocked(api.saveQuickInput).mockResolvedValue([valid]);
    const reloading = refreshQuickInputs();
    const saving = saveQuickInput(valid);
    await Promise.resolve();
    expect(api.saveQuickInput).not.toHaveBeenCalled();
    reply([]);
    await Promise.all([reloading, saving]);
    expect(quickInputs()).toEqual([valid]);
    vi.mocked(api.deleteQuickInput).mockRejectedValue(new Error("offline"));
    await expect(deleteQuickInput(valid.id)).rejects.toThrow("offline");
    expect(quickInputs()).toEqual([valid]);
  });

  it("records both platforms, uses the physical key and leaves AltGr typing alone", () => {
    expect(readQuickInputShortcut(chord({ ctrlKey: true, altKey: true, shiftKey: true, key: "Y" }))).toBe("Mod-Alt-Shift-Y");
    expect(readQuickInputShortcut(chord({ metaKey: true, altKey: true, key: "¥" }))).toBe("Mod-Alt-Y");
    expect(readQuickInputShortcut(chord({ ctrlKey: true, altKey: true, key: "¥" }))).toBe("");
    expect(readQuickInputShortcut(chord({ ctrlKey: true, altKey: true, getModifierState: (modifier) => modifier === "AltGraph" }))).toBe("");
    expect(readQuickInputShortcut(chord({ key: "F8", code: "F8" }))).toBe("F8");
    expect(readQuickInputShortcut(chord({ key: ":", code: "Semicolon", altKey: true, shiftKey: true }))).toBe("Alt-Shift-;");
    expect(readQuickInputShortcut(chord({ key: "Tab", code: "Tab", ctrlKey: true }))).toBe("");
  });
});
