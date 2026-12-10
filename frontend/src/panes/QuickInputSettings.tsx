import { closeBracketsKeymap, completionKeymap } from "@codemirror/autocomplete";
import { defaultKeymap, historyKeymap } from "@codemirror/commands";
import { foldKeymap } from "@codemirror/language";
import { searchKeymap } from "@codemirror/search";
import type { KeyBinding } from "@codemirror/view";
import { useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import type { Keymap } from "../appearance";
import { pick, usePick } from "../i18n";
import { shortcut } from "../keys";
import {
  deleteQuickInput,
  newQuickInput,
  quickInputShortcutError,
  quickInputs,
  readQuickInputShortcut,
  refreshQuickInputs,
  saveQuickInput,
  SHORTCUT_PROMPT,
  useQuickInputs,
  type QuickInputRule,
  type QuickInputSide,
} from "../quick-input";
import { Button } from "../ui/Button";
import { Field, Switch, TextArea } from "../ui/controls";
import { emacsKeys } from "../vendor/codemirror-emacs";

function normalizedKey(chord: string): string {
  const parts = chord.split("-");
  const key = parts.pop()!;
  const modifiers: string[] = [];
  if (parts.some((part) => ["Mod", "Cmd", "Ctrl", "C", "CMD"].includes(part))) modifiers.push("Mod");
  if (parts.includes("Alt") || parts.includes("M")) modifiers.push("Alt");
  if (parts.includes("Shift") || parts.includes("S")) modifiers.push("Shift");
  return [...modifiers, key.length === 1 ? key.toUpperCase() : key].join("-");
}

function normalizedKeys(binding: KeyBinding): string[] {
  return [binding.key, binding.win, binding.mac, binding.linux].flatMap((chord) => {
    if (!chord) return [];
    const regular = normalizedKey(chord);
    return binding.shift && !chord.split("-").includes("Shift")
      ? [regular, normalizedKey(`Shift-${chord}`)] : [regular];
  });
}

const SOURCE_KEYS = new Set([
  "F2", "Mod-.", "Mod-Alt-M", "Mod-Shift-[", "Mod-Shift-]",
  ...[
    ...defaultKeymap, ...historyKeymap, ...searchKeymap,
    ...foldKeymap, ...closeBracketsKeymap, ...completionKeymap,
  ].flatMap(normalizedKeys),
]);
const EMACS_KEYS = new Set(Object.keys(emacsKeys).flatMap((alternatives) =>
  alternatives.split("|").map((binding) => normalizedKey(binding.split(" ")[0])),
));

function shortcutError(chord: string, id: string, keymap: Keymap) {
  if (chord && (SOURCE_KEYS.has(chord) || (keymap === "emacs" && EMACS_KEYS.has(chord)))) {
    return pick("此快捷键已被源码编辑器占用。", "This shortcut is already used by the source editor.");
  }
  return quickInputShortcutError(chord, id, quickInputs());
}

function SideFields({ label, value, onChange }: {
  label: "Prefix" | "Suffix";
  value: QuickInputSide;
  onChange: (patch: Partial<QuickInputSide>) => void;
}) {
  const t = usePick();
  const display = label === "Prefix" ? t("前缀", "Prefix") : t("后缀", "Suffix");
  return (
    <fieldset className="min-w-0 rounded-control border border-line px-3 pb-3">
      <legend className="px-1">{display}</legend>
      <div className="flex flex-wrap gap-x-5 gap-y-2 py-2 text-small">
        <label className="flex cursor-pointer items-center gap-2">
          <Switch checked={value.enabled} aria-label={t(`启用${display}`, `Enable ${label}`)} onChange={(enabled) => onChange({ enabled })} />
          {t("启用", "Enable")}
        </label>
        <label className="flex items-center gap-2">
          <Switch className="disabled:opacity-60" checked={value.ownLine} aria-label={t(`${display}独占一行`, `${label} on its own line`)} disabled={!value.enabled}
            onChange={(ownLine) => onChange({ ownLine })} />
          {t("独占一行", "Own line")}
        </label>
      </div>
      <TextArea
        className="nx-textarea w-full font-mono text-small disabled:opacity-60"
        aria-label={display}
        disabled={!value.enabled}
        rows={2}
        spellCheck={false}
        value={value.text}
        onChange={(event) => onChange({ text: event.target.value })}
      />
    </fieldset>
  );
}

function ruleProblem(problem: unknown, fallback: string): string {
  return problem instanceof Error && !(problem instanceof TypeError) && problem.message ? problem.message : fallback;
}

function QuickInputForm({ rule, keymap, onClose }: { rule: QuickInputRule; keymap: Keymap; onClose: () => void }) {
  const t = usePick();
  const [draft, setDraft] = useState(rule);
  const [recording, setRecording] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const update = (patch: Partial<QuickInputRule>) => {
    setDraft((previous) => ({ ...previous, ...patch }));
    setError("");
  };

  const recordKey = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (!recording || event.key === "Tab") return;
    event.preventDefault();
    event.stopPropagation();
    if (event.key === "Escape") {
      setRecording(false);
      setError("");
      return;
    }
    if (event.repeat || event.nativeEvent.isComposing || ["Shift", "Control", "Meta", "Alt", "AltGraph"].includes(event.key)) return;
    const chord = readQuickInputShortcut(event.nativeEvent);
    const problem = chord
      ? shortcutError(chord, draft.id, keymap)
      : t("请使用 Ctrl、Command 或 Alt 加按键，或选择功能键。", SHORTCUT_PROMPT);
    if (problem) {
      setError(problem);
      return;
    }
    update({ shortcut: chord });
    setRecording(false);
  };

  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    const occupied = draft.shortcut !== rule.shortcut && shortcutError(draft.shortcut, draft.id, keymap);
    if (occupied) {
      setError(occupied);
      return;
    }
    setError("");
    setSaving(true);
    try {
      await saveQuickInput(draft);
      onClose();
    } catch (problem) {
      setError(ruleProblem(problem, t("无法保存该规则。", "Could not save the rule.")));
      setSaving(false);
    }
  };

  return (
    <form className="py-2" data-testid="quick-input-form" autoComplete="off" onSubmit={save}>
      <fieldset className="grid min-w-0 gap-3" disabled={saving}>
        <label className="grid min-w-0 gap-1">
          {t("名称", "Name")}
          <Field autoFocus value={draft.name} onChange={(event) => update({ name: event.target.value })} />
        </label>
        <label className="grid min-w-0 gap-1">
          {t("命令", "Command")}
          <Field className="nx-field-mono" placeholder="\cf / %fix" spellCheck={false}
            value={draft.command} onChange={(event) => update({ command: event.target.value })} />
        </label>
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span>{t("快捷键", "Shortcut")}</span>
          <Button
            variant="ghost"
            aria-label={t("录制快捷键", "Record shortcut")}
            aria-description={recording ? t("请按下快捷键，或按 Escape 取消。", "Press the shortcut, or press Escape to cancel.") :
              draft.shortcut ? shortcut(draft.shortcut).both : undefined}
            aria-pressed={recording}
            onClick={() => { setRecording(!recording); setError(""); }}
            onBlur={() => setRecording(false)}
            onKeyDown={recordKey}
          >
            {recording
              ? t("请按下快捷键…", "Press the shortcut…")
              : draft.shortcut
                ? shortcut(draft.shortcut).both
                : t("录制快捷键", "Record shortcut")}
          </Button>
          {draft.shortcut ? <Button onClick={() => update({ shortcut: "" })}>{t("清除快捷键", "Clear shortcut")}</Button> : null}
        </div>
        <SideFields label="Prefix" value={draft.prefix} onChange={(patch) => update({ prefix: { ...draft.prefix, ...patch } })} />
        <SideFields label="Suffix" value={draft.suffix} onChange={(patch) => update({ suffix: { ...draft.suffix, ...patch } })} />
        <label className="flex cursor-pointer items-center gap-2">
          <Switch checked={draft.showInMenu} aria-label={t("在预览右键菜单中显示", "Show in preview context menu")} onChange={(showInMenu) => update({ showInMenu })} />
          {t("在预览右键菜单中显示", "Show in preview context menu")}
        </label>
        {error ? <p role="alert" className="text-small text-error">{error}</p> : null}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>{t("取消", "Cancel")}</Button>
          <Button variant="pen" type="submit">{saving ? t("正在保存…", "Saving…") : t("保存", "Save")}</Button>
        </div>
      </fieldset>
    </form>
  );
}

export default function QuickInputSettings({ keymap }: { keymap: Keymap }) {
  const t = usePick();
  const rules = useQuickInputs();
  const [editing, setEditing] = useState<QuickInputRule | null>(null);
  const [load, setLoad] = useState<"loading" | "ready" | "failed">("loading");
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState("");
  const add = useRef<HTMLButtonElement>(null);
  const editButtons = useRef(new Map<string, HTMLButtonElement>());
  const reload = useCallback(() => {
    setLoad("loading");
    void refreshQuickInputs().then(() => setLoad("ready"), () => setLoad("failed"));
  }, []);
  useEffect(reload, [reload]);

  const remove = async (id: string) => {
    setError("");
    setDeleting(true);
    try {
      await deleteQuickInput(id);
      requestAnimationFrame(() => add.current?.focus());
    } catch (problem) {
      setError(ruleProblem(problem, t("无法删除该规则。", "Could not delete the rule.")));
    } finally {
      setDeleting(false);
    }
  };

  if (load === "loading") return <p className="py-2 text-small text-ink-3" role="status">{t("正在加载规则…", "Loading rules…")}</p>;
  if (load === "failed") return (
    <div className="flex flex-wrap items-center gap-2 py-2">
      <p className="text-small text-error" role="alert">{t("无法加载快捷输入规则。", "Could not load Quick Input rules.")}</p>
      <Button variant="ghost" onClick={reload}>{t("重试", "Retry")}</Button>
    </div>
  );

  if (editing) {
    return <QuickInputForm rule={editing} keymap={keymap} onClose={() => {
      setEditing(null);
      requestAnimationFrame(() => (editButtons.current.get(editing.id) || add.current)?.focus());
    }} />;
  }

  return (
    <div className="min-w-0 py-2">
      <Button ref={add} variant="pen" disabled={deleting} onClick={() => { setError(""); setEditing(newQuickInput()); }}>
        {t("添加规则", "Add rule")}
      </Button>
      {error ? <p role="alert" className="mt-2 text-small text-error">{error}</p> : null}
      {rules.length ? (
        <ul className="mt-3">
          {rules.map((rule) => (
            <li className="nx-settings-row" key={rule.id}>
              <div className="nx-settings-text">
                <span className="wrap-anywhere">{rule.name}</span>
                {rule.command || rule.shortcut ? (
                  <small className="wrap-anywhere">
                    {rule.command ? <code>{rule.command}</code> : null}
                    {rule.command && rule.shortcut ? " · " : ""}
                    {rule.shortcut ? shortcut(rule.shortcut).both : null}
                  </small>
                ) : null}
              </div>
              <div className="flex shrink-0 gap-1">
                <Button aria-label={t(`编辑 ${rule.name}`, `Edit ${rule.name}`)} disabled={deleting} ref={(button) => {
                  if (button) editButtons.current.set(rule.id, button);
                  else editButtons.current.delete(rule.id);
                }} onClick={() => { setError(""); setEditing(rule); }}>{t("编辑", "Edit")}</Button>
                <Button variant="danger" aria-label={t(`删除 ${rule.name}`, `Delete ${rule.name}`)} disabled={deleting}
                  onClick={() => void remove(rule.id)}>{t("删除", "Delete")}</Button>
              </div>
            </li>
          ))}
        </ul>
      ) : <p className="mt-3 text-small text-ink-3">{t("尚未配置快捷输入规则。", "No Quick Input rules yet.")}</p>}
    </div>
  );
}
