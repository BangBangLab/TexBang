import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import api from "../../api";
import { usePublishedHandle } from "../../hooks/useStableHooks";
import { usePick } from "../../i18n";
import { get, useStore } from "../../store";
import { findNode } from "../../tree";
import { Button } from "../../ui/Button";
import { Chip, Pressable, TextArea } from "../../ui/controls";
import { ClipIcon, DocIcon, HighlightIcon, PlusIcon, SendIcon, StopIcon } from "../../ui/icons";
import { MenuItem } from "../../ui/Menu";
import AgentSettings from "./AgentSettings";
import ConversationBar, { type Conversations } from "./Conversations";
import { ControlMenu } from "./ControlMenu";
import { FileIcon } from "../FileIcon";
import { ATTACHABLE, hasThumbnail, iconFor, NX_PATH } from "../file-kinds";
import { extractImageFiles } from "../terminal-clipboard";
import type { Attachment, Selection } from "./draft";
import type { Command, Send, Session } from "./state";

export type ComposerHandle = { focus(): void; write(text: string): void };
const MAX_PROMPT = 64_000;

function AttachmentIcon({ item }: { item: Attachment }) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    if (!item.file || !hasThumbnail(item.name) || !URL.createObjectURL) return;
    const src = URL.createObjectURL(item.file);
    setUrl(src);
    return () => URL.revokeObjectURL(src);
  }, [item.file, item.name]);
  return url ? <img alt="" src={url} className="size-4 rounded-sm object-cover" /> :
    <span className="nx-attachment-glyph"><FileIcon name={iconFor(item.name)} /></span>;
}

function selectionName(selection: NonNullable<Selection>) {
  const { path, fromLine, toLine } = selection;
  return `${path}:${fromLine}${toLine === fromLine ? "" : `-${toLine}`}`;
}

function commandMatches(commands: Command[], text: string) {
  if (!/^\/\S*$/.test(text)) return [];
  const head = text.slice(1).toLowerCase();
  return commands.filter((command) => command.name.toLowerCase().startsWith(head)).slice(0, 8);
}

export default function Composer({
  projectId, label, session, enabled, send, handleRef, navigation,
}: {
  projectId: string;
  label: string;
  session: Session;
  navigation?: Conversations;
  enabled: boolean;
  send: Send;
  handleRef: (handle: ComposerHandle | null) => void;
}) {
  const t = usePick();
  const input = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [text, setText] = useState(navigation?.draft?.text ?? "");
  const [files, setFiles] = useState<Attachment[]>(navigation?.draft?.files ?? []);
  const [selection, setSelection] = useState<Selection>(navigation?.draft?.selection ?? null);
  useLayoutEffect(() => {
    navigation?.remember({ text, files, selection });
  }, [text, files, selection, navigation]);
  const [notice, setNotice] = useState("");
  const [dropping, setDropping] = useState(false);
  const [confirm, setConfirm] = useState<"fresh" | "close" | null>(null);
  const [suggest, setSuggest] = useState(false);
  const [cursor, setCursor] = useState(0);
  const [sending, setSending] = useState(false);
  const optionsId = useId();
  const activePath = useStore((s) => s.activePath);
  const selected = useStore((s) => s.selected);
  const { busy, commands } = session;
  const locked = !enabled || busy || sending || session.switching || !!session.pending.length;
  const matches = useMemo(() => commandMatches(commands, text), [commands, text]);
  const suggesting = suggest && !!matches.length;
  const focus = () => input.current?.focus({ preventScroll: true });

  usePublishedHandle(handleRef, () => ({
    focus,
    write: (prompt) => {
      setText((old) => old ? `${old}\n${prompt}` : prompt);
      if (get().selected) setSelection(get().selected);
      setSuggest(false);
    },
  }), []);

  // A server rejection or a dropped socket leaves the draft available.
  // Only a user echo from this window acknowledges a submitted question.
  const submitted = useRef({ index: 0, text: "" });
  useLayoutEffect(() => {
    if (!sending) return;
    const { index, text } = submitted.current;
    const received = session.rows.slice(index);
    if (received.some((row) => row.type === "user" && row.text === text)) {
      setText("");
      setFiles([]);
      setSelection(null);
      setSending(false);
    } else if (!enabled || busy || received.some((row) => row.type === "error")) {
      setSending(false);
    }
  }, [sending, enabled, busy, session.rows]);

  function reference(path: string) {
    if (findNode(get().tree, path)?.type !== "file") return;
    setFiles((old) => old.some((item) => item.path === path) ? old : [...old, { name: path, path }]);
    focus();
  }

  async function attach(incoming: File[]) {
    if (!incoming.length || sending) return;
    const total = [...files.filter((item) => item.file), ...incoming];
    if (total.length > 10 || total.filter((item) => iconFor(item.name) === "image").length > 6) {
      setNotice(t("每次最多附加 10 个文件，其中图片不超过 6 张。", "Attach up to 10 files, including up to 6 images."));
      return;
    }
    const queue = incoming.map((file): Attachment => ({ file, name: file.name }));
    setFiles((old) => [...old, ...queue]);
    setNotice("");
    focus();
    for (const item of queue) {
      let result: Partial<Attachment>;
      try {
        const upload = await api.attach(projectId, item.file!);
        result = { path: upload.path };
      } catch (err) {
        result = { error: err instanceof Error ? err.message : t("上传失败", "Upload failed") };
      }
      setFiles((old) => old.map((f) => f === item ? { ...f, ...result } : f));
    }
  }

  const prompt = [
    text.trim(),
    ...files.filter((f) => !f.file).map((f) => `@${f.path}`),
    selection ? `${selectionName(selection)}\n${selection.text}` : "",
  ].filter(Boolean).join("\n\n");
  const tooLong = prompt.length > MAX_PROMPT;
  const canSend = !locked && !tooLong
    && (!!prompt || files.length > 0) && files.every((f) => f.path);

  function submit() {
    if (!canSend) return;
    const attachments = [...new Set(files.flatMap((f) => f.file && f.path ? [f.path] : []))];
    if (!send({ type: "prompt", text: prompt, attachments })) return;
    submitted.current = { index: session.rows.length, text: prompt };
    setSending(true);
    setSuggest(false);
    setNotice("");
    setConfirm(null);
    focus();
  }

  const complete = (name: string) => {
    setText(`/${name} `);
    setSuggest(false);
    focus();
  };
  const placeholder = dropping
    ? t("松开以附加文件", "Drop to attach files")
    : t(`给 ${label} 发送消息`, `Message ${label}`);
  const contextLabel = selected
    ? t("引用选中的源码", "Quote selected source")
    : t(`引用当前文件 ${activePath}`, `Reference current file ${activePath}`);

  return (
    <div className="nx-gui-width nx-gui-foot">
      {confirm && (
        <div className="nx-confirm" role="alert">
          <p>{confirm === "close"
            ? t("关闭后可从历史会话继续。未发送的草稿会丢失。", "You can resume this chat from history. Unsent drafts will be lost.")
            : t("在此窗口另起会话？原对话会保存在历史会话中，草稿会保留。", "Start a new chat in this window? The current conversation stays in history and your draft is kept.")}</p>
          <div className="nx-confirm-actions">
            <Button size="inline" onClick={() => setConfirm(null)}>{t("取消", "Cancel")}</Button>
            <Button size="inline" variant={confirm === "close" ? "danger" : "ghost"} data-testid={`gui-${confirm}-confirm`}
              disabled={confirm === "close" ? !navigation?.close || navigation.mutating : locked}
              onClick={() => {
                if (confirm === "close") navigation?.close?.();
                else if (!send({ type: "new" })) return;
                setConfirm(null);
              }}
            >{confirm === "close" ? t("关闭窗口", "Close window") : t("另起会话", "Start fresh")}</Button>
          </div>
        </div>
      )}
      {(notice || tooLong) && (
        <p role="alert" className="t-meta text-error">
          {tooLong ? t("消息与引用合计不能超过 64,000 字。", "Message and references exceed 64,000 characters.") : notice}
        </p>
      )}
      {files.map((item, index) => item.error && (
        <p key={index} role="alert" className="t-meta text-error">{item.name} · {item.error}</p>
      ))}
      <div
        className="nx-composer"
        data-dropping={dropping || undefined}
        data-working={busy ? session.pending.length ? "waiting" : "active" : undefined}
        onDragOver={(event) => {
          const { types } = event.dataTransfer;
          if (!types.includes(NX_PATH) && !types.includes("Files")) return;
          event.preventDefault();
          event.dataTransfer.dropEffect = types.includes(NX_PATH) ? "link" : "copy";
          setDropping(true);
        }}
        onDragLeave={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDropping(false);
        }}
        onDrop={(event) => {
          setDropping(false);
          const path = event.dataTransfer.getData(NX_PATH);
          if (!path && !event.dataTransfer.files.length) return;
          event.preventDefault();
          event.stopPropagation();
          if (sending) return;
          if (path) reference(path);
          else void attach(Array.from(event.dataTransfer.files));
        }}
      >
        {selection || files.length ? (
          <div className="nx-gui-files">
            {selection && (
              <Chip mono title={selection.text} removeLabel={t("移除选区", "Remove selection")} onRemove={() => setSelection(null)}>
                <HighlightIcon size={13} /><span className="truncate">{selectionName(selection)}</span>
              </Chip>
            )}
            {files.map((item, index) => (
              <Chip mono key={index} title={item.name}
                removeLabel={t(`移除 ${item.name}`, `Remove ${item.name}`)}
                onRemove={() => { setFiles((old) => old.filter((f) => f !== item)); setNotice(""); }}>
                <AttachmentIcon item={item} />
                <span className="truncate">{item.name}</span>
                {!item.path && !item.error && <i className="nx-working nx-gui-dot" />}
              </Chip>
            ))}
          </div>
        ) : null}
        {suggesting && (
          <div className="nx-gui-commands" role="listbox" id={optionsId} aria-label={t("助手命令", "Agent commands")}>
            {matches.map(({ name, description }, index) => (
              <Pressable
                id={`${optionsId}-${index}`} key={name} role="option" aria-selected={cursor === index}
                tabIndex={-1} onMouseDown={(event) => event.preventDefault()} onClick={() => complete(name)}
              >
                <span className="t-code-sm">/{name}</span>
                <span className="t-meta truncate text-ink-3">{description}</span>
              </Pressable>
            ))}
          </div>
        )}
        <TextArea
          ref={input}
          className="nx-composer-box"
          data-testid="gui-prompt"
          rows={2} readOnly={sending}
          placeholder={placeholder} aria-label={placeholder}
          aria-controls={suggesting ? optionsId : undefined}
          aria-activedescendant={suggesting ? `${optionsId}-${cursor}` : undefined}
          value={text}
          onChange={(event) => { setText(event.target.value); setCursor(0); setSuggest(true); }}
          onBlur={() => setSuggest(false)}
          onPaste={(event) => {
            const images = extractImageFiles(event.clipboardData);
            const items = images.length ? images : Array.from(event.clipboardData.files);
            if (!items.length) return;
            event.preventDefault();
            void attach(items);
          }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing || event.keyCode === 229) return;
            if (suggesting) {
              if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                event.preventDefault();
                const next = (cursor + (event.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length;
                setCursor(next);
                document.getElementById(`${optionsId}-${next}`)?.scrollIntoView?.({ block: "nearest" });
                return;
              }
              if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                setSuggest(false);
                return;
              }
              if ((event.key === "Tab" || (event.key === "Enter" && text !== `/${matches[cursor]?.name}`)) && !event.shiftKey) {
                event.preventDefault();
                complete(matches[cursor]?.name ?? matches[0].name);
                return;
              }
            }
            if (event.key === "Enter" && !event.shiftKey && !event.altKey) {
              event.preventDefault();
              submit();
            }
          }}
        />
        <div className="nx-composer-tools">
          <input ref={picker} type="file" hidden multiple accept={[...ATTACHABLE].join(",")}
            onChange={(event) => { void attach(Array.from(event.target.files ?? [])); event.target.value = ""; }} />
          <ControlMenu name="add" icon={<PlusIcon />} label={t("添加附件或引用", "Add files or references")}
            disabled={sending}>
            {(close) => (
              <>
                <MenuItem data-testid="gui-attach" icon={<ClipIcon size={14} />}
                  onClick={() => { close(); picker.current?.click(); }}>
                  {t("附加文件", "Attach files")}
                </MenuItem>
                {(selected || activePath) && (
                  <MenuItem data-testid="gui-reference" title={contextLabel}
                    icon={selected ? <HighlightIcon size={14} /> : <DocIcon size={14} />}
                    onClick={() => {
                      close();
                      if (selected) { setSelection(selected); focus(); }
                      else if (activePath) reference(activePath);
                    }}>
                    {contextLabel}
                  </MenuItem>
                )}
              </>
            )}
          </ControlMenu>
          <AgentSettings session={session} disabled={locked} send={(message) => {
            // The menu button loses focus when it locks for acknowledgement.
            // Return to the draft now, before the writer can focus another pane.
            focus();
            return send(message);
          }} />
          <Pressable
            className="nx-send"
            data-testid={busy ? "gui-stop" : "gui-send"}
            aria-label={busy ? t("停止生成", "Stop generating") : t("发送", "Send")}
            disabled={busy ? !enabled : !canSend}
            onClick={() => busy ? send({ type: "cancel" }) : submit()}
          >
            {busy ? <StopIcon /> : <SendIcon />}
          </Pressable>
        </div>
      </div>
      <ConversationBar navigation={navigation} session={session} enabled={enabled}
        draft={!!text || !!files.length || !!selection} canStart={!locked && !!session.rows.length}
        onConfirm={setConfirm} />
    </div>
  );
}
