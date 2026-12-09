import { useSyncExternalStore } from "react";
import { ACTIONS, matchesChord, type KeyLike } from "./actions";
import api from "./api";
import { forget, recallText } from "./remember";

export type QuickInputSide = { enabled: boolean; text: string; ownLine: boolean };
export type QuickInputRule = {
  id: string;
  name: string;
  shortcut: string;
  command: string;
  showInMenu: boolean;
  prefix: QuickInputSide;
  suffix: QuickInputSide;
};

const LEGACY_KEY = "nexttex.quick-input";
const EMPTY: readonly QuickInputRule[] = [];
const RULE_ID = /^[A-Za-z0-9_-]{1,80}$/;
const COMMAND = /^[\\%][A-Za-z0-9@_-]+$/;
const PUNCTUATION_KEYS = Array.from("[].,/\\';=`");
const FUNCTION_KEY = /^F(?:[1-9]|1[0-2])$/;
export const SHORTCUT_PROMPT = "Use Ctrl, Command or Alt with a key, or choose a function key.";

// Browser and OS actions that a source shortcut must leave available.
const BROWSER_SHORTCUTS = new Set([
  "F1", "F3", "F5", "F6", "F7", "F10", "F11", "F12",
  "Alt-F4", "Mod-Alt-I", "Mod-Alt-J", "Alt-D",
  "Mod-A", "Mod-C", "Mod-E", "Mod-H", "Mod-J", "Mod-L", "Mod-M", "Mod-N", "Mod-O",
  "Mod-P", "Mod-Q", "Mod-R", "Mod-T", "Mod-U", "Mod-V", "Mod-W", "Mod-X",
  "Mod-Shift-C", "Mod-Shift-I", "Mod-Shift-J", "Mod-Shift-N", "Mod-Shift-P",
  "Mod-Shift-Q", "Mod-Shift-R", "Mod-Shift-T", "Mod-Shift-V", "Mod-Shift-W",
  ...Array.from("0123456789", (key) => `Mod-${key}`),
]);

export function newQuickInput(): QuickInputRule {
  return {
    id: crypto.getRandomValues(new Uint32Array(4)).join("-"),
    name: "", shortcut: "", command: "", showInMenu: false,
    prefix: { enabled: true, text: "", ownLine: false },
    suffix: { enabled: false, text: "", ownLine: false },
  };
}

/** Use the same physical keys and modifier convention as app chords. */
export function readQuickInputShortcut(event: KeyLike): string {
  const modifiers = [event.ctrlKey || event.metaKey ? "Mod" : "", event.altKey ? "Alt" : "", event.shiftKey ? "Shift" : ""]
    .filter(Boolean);
  const functional = FUNCTION_KEY.test(event.key);
  if (!functional && !event.ctrlKey && !event.metaKey && !event.altKey) return "";
  const base = /^(?:Key([A-Z])|Digit([0-9]))$/.exec(event.code)?.slice(1).find(Boolean);
  const keys = functional ? [event.key] : base ? [base] : PUNCTUATION_KEYS;
  for (const key of keys) {
    const chord = [...modifiers, key].join("-");
    if (matchesChord(event, chord)) return chord;
  }
  return "";
}

export function quickInputShortcutError(shortcut: string, id: string, rules: readonly QuickInputRule[]) {
  if (!shortcut) return "";
  const parts = /^(Mod-)?(Alt-)?(Shift-)?(.+)$/.exec(shortcut);
  const key = parts?.[4] ?? "";
  const valid = FUNCTION_KEY.test(key) ||
    ((parts?.[1] || parts?.[2]) && (/^[A-Z0-9]$/.test(key) || PUNCTUATION_KEYS.includes(key)));
  if (!valid) return SHORTCUT_PROMPT;
  if (ACTIONS.some((action) => action.chord === shortcut) || BROWSER_SHORTCUTS.has(shortcut)) {
    return "This shortcut is already used by the app or browser.";
  }
  const existing = rules.find((rule) => rule.id !== id && rule.shortcut === shortcut);
  return existing ? `This shortcut is already assigned to “${existing.name}”.` : "";
}

function ruleError(rule: QuickInputRule, rules: readonly QuickInputRule[]) {
  if (!rule.name.trim()) return "Enter a rule name.";
  if (![rule.prefix, rule.suffix].some((side) => side.enabled && side.text.length)) return "Enter text on an enabled side.";
  if (rule.command && !COMMAND.test(rule.command)) return "Start the command with \\ or %, followed by letters, numbers, @, _ or -.";
  if (rule.command && rules.some((other) => other.id !== rule.id && other.command === rule.command)) {
    return "This command is already assigned to another rule.";
  }
  return quickInputShortcutError(rule.shortcut, rule.id, rules);
}

function isSide(value: unknown): value is QuickInputSide {
  const side = value as QuickInputSide | undefined;
  return !!side && typeof side.enabled === "boolean" && typeof side.text === "string" && typeof side.ownLine === "boolean";
}

function isRule(value: unknown): value is QuickInputRule {
  const rule = value as QuickInputRule | undefined;
  return !!rule && typeof rule.id === "string" && RULE_ID.test(rule.id) && typeof rule.name === "string" &&
    typeof rule.shortcut === "string" && typeof rule.command === "string" && typeof rule.showInMenu === "boolean" &&
    isSide(rule.prefix) && isSide(rule.suffix);
}

function legacyRules(raw: string): readonly QuickInputRule[] {
  try {
    const values: unknown = JSON.parse(raw);
    if (!Array.isArray(values)) return EMPTY;
    const rules: QuickInputRule[] = [];
    for (const value of values) {
      if (isRule(value) && !rules.some((rule) => rule.id === value.id) && !ruleError(value, rules)) rules.push(value);
    }
    return rules.length ? rules : EMPTY;
  } catch {
    return EMPTY;
  }
}

let current: readonly QuickInputRule[] = EMPTY;
const listeners = new Set<() => void>();
let pending = Promise.resolve();
let refreshing: Promise<void> | null = null;

export function quickInputs(): readonly QuickInputRule[] {
  return current;
}

/** Refreshes and writes share a queue so an older response cannot undo a newer one. */
function updateRules(load: () => Promise<QuickInputRule[]>): Promise<void> {
  const update = pending.then(load).then((rules) => {
    current = rules.length ? rules : EMPTY;
    listeners.forEach((notify) => notify());
  });
  pending = update.catch(() => undefined);
  return update;
}

export function refreshQuickInputs(): Promise<void> {
  refreshing ??= updateRules(async () => {
    const raw = recallText(LEGACY_KEY);
    const legacy = raw ? legacyRules(raw) : EMPTY;
    const rules = legacy.length ? await api.importQuickInputs(legacy) : await api.quickInputs();
    if (raw && recallText(LEGACY_KEY) === raw) forget(LEGACY_KEY);
    return rules;
  }).finally(() => { refreshing = null; });
  return refreshing;
}

export function saveQuickInput(draft: QuickInputRule): Promise<void> {
  return updateRules(() => {
    const rule = { ...draft, name: draft.name.trim(), command: draft.command.trim() };
    const error = ruleError(rule, current);
    if (error) throw new Error(error);
    return api.saveQuickInput(rule);
  });
}

export function deleteQuickInput(id: string): Promise<void> {
  return updateRules(() => api.deleteQuickInput(id));
}

function subscribe(notify: () => void) {
  listeners.add(notify);
  return () => { listeners.delete(notify); };
}

export function useQuickInputs(): readonly QuickInputRule[] {
  return useSyncExternalStore(subscribe, quickInputs, () => EMPTY);
}
