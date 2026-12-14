import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { json, request } from "../http";
import { usePick } from "../i18n";
import { Button } from "../ui/Button";
import { Chip, Field, Pressable } from "../ui/controls";
import { PlusIcon } from "../ui/icons";

const limit = 20;
const length = 100;
const key = "highlight_presets";
const path = "/auth/preferences";
const shorten = (text: string) => Array.from(text).slice(0, length).join("");

export function presetLabel(text: string) {
  const chars = Array.from(text);
  return chars.length <= 8 ? text : chars.slice(0, 7).join("") + "…";
}

export function presets(value: unknown) {
  const items = Array.isArray(value) ? value.filter((s): s is string => typeof s === "string") : [];
  return [...new Set(items.map(s => shorten(s.trim())).filter(Boolean))].slice(0, limit);
}

// A card can unmount on the same pointer press that commits the field.
// Finish that write before another card in this window reads the list.
let pending = Promise.resolve();
function update(change?: (items: string[]) => string[]) {
  const work = pending.then(async () => {
    const { value } = await request<{ value: unknown }>(path + "?key=" + key, { cache: "no-store" });
    const saved = presets(value);
    if (!change) return saved;
    const next = presets(change(saved));
    await request(path, json({ key, value: next }, "PUT"));
    return next;
  });
  pending = work.then(() => {}, () => {});
  return work;
}

function NewPreset({ save }: { save: (text: string) => void }) {
  const t = usePick();
  const [value, setValue] = useState("");
  const draft = useRef("");
  const composing = useRef(false);
  function finish() {
    const text = draft.current;
    draft.current = "";
    save(text);
  }
  useLayoutEffect(() => () => { if (draft.current) finish(); }, []);
  const change = (text: string) => {
    draft.current = composing.current ? text : shorten(text);
    setValue(draft.current);
  };
  return <Field autoFocus frameClassName="nx-preset-field" data-testid="highlight-preset-input"
    aria-label={t("新预设指令", "New preset")} placeholder={t("输入预设指令…", "New preset…")} value={value}
    onChange={e => change(e.currentTarget.value)} onBlur={finish}
    onCompositionStart={() => { composing.current = true; }}
    onCompositionEnd={e => { composing.current = false; change(e.currentTarget.value); }}
    onKeyDown={e => {
      if (composing.current || e.nativeEvent.isComposing || !["Enter", "Escape"].includes(e.key)) return;
      e.preventDefault(); e.stopPropagation();
      if (e.key === "Escape") draft.current = "";
      e.currentTarget.blur();
    }} />;
}

export default function Presets({ insert }: { insert: (text: string) => void }) {
  const t = usePick();
  const [items, setItems] = useState<string[]>([]);
  const [editing, setEditing] = useState(false);
  const [failed, setFailed] = useState(false);
  function refresh(change?: (items: string[]) => string[]) {
    void update(change).then(next => { setItems(next); setFailed(false); }, () => setFailed(true));
  }
  useEffect(() => { refresh(); }, []);
  const full = items.length >= limit;
  const label = full ? t("最多 20 条预设指令", "Up to 20 presets") : t("添加预设指令", "Add preset");
  return <div className="nx-highlight-presets" data-testid="highlight-presets">
    <Button size="inline" variant="ghost" className="nx-preset-add" data-testid="highlight-preset-add"
      title={label} aria-label={label} disabled={full || editing} onClick={() => setEditing(true)}>
      <PlusIcon size={14} />
    </Button>
    {editing && <NewPreset save={text => {
      setEditing(false);
      if (text.trim()) refresh(current => [...current, text]);
    }} />}
    {items.map(text => <Chip className="nx-preset" key={text}
      removeLabel={t("删除预设", "Delete preset") + " " + text}
      onRemove={() => refresh(current => current.filter(item => item !== text))}>
      <Pressable className="truncate" title={text} aria-label={text} data-testid="highlight-preset"
        onMouseDown={e => e.preventDefault()} onClick={() => insert(text)}>{presetLabel(text)}</Pressable>
    </Chip>)}
    {failed && <span role="status" className="t-meta text-error">{t("预设同步失败", "Could not sync presets")}</span>}
  </div>;
}
