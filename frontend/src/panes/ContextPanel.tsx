import { useEffect, useRef, useState } from "react";
import api from "../api";
import { usePick } from "../i18n";
import { get, refreshContext, set, useStore } from "../store";
import { Button } from "../ui/Button";
import { DocIcon } from "../ui/icons";
import { agentName, type Provider } from "../agent-name";
import type { PromptEntry } from "./slash-prompts";
import { Pressable, TextArea } from "../ui/controls";

function kindsFor(t: (zh: string, en: string) => string): {
  key: "style" | "voice" | "source";
  label: string;
  editableSummary: boolean;
  hint: (name: string, displayName: string) => string;
}[] {
  return [
    {
      key: "style",
      label: t("模板与格式", "Template and formatting"),
      editableSummary: true,
      hint: (name, displayName) =>
        t(
          `手册、格式规范或 ${displayName} 必须遵循的模板；提炼或手写规则后同步至 AGENTS.md。`,
          `A handbook, style guide, or template ${name} must follow. Rules sync to AGENTS.md.`,
        ),
    },
    {
      key: "voice",
      label: t("写作风格", "Writing voice"),
      editableSummary: true,
      hint: () =>
        t(
          "你写过的论文或章节，提炼或手写行文风格规则后同步至 AGENTS.md。",
          "Papers or chapters you wrote. Voice rules sync to AGENTS.md.",
        ),
    },
    {
      key: "source",
      label: t("参考资料", "Background reading"),
      editableSummary: false,
      hint: () =>
        t(
          "可供参考的资料，提取纯文本路径写入 AGENTS.md，供各助手按需查阅引用。",
          "Sources to draw on. Extracted text paths are indexed in AGENTS.md for on-demand reading.",
        ),
    },
  ];
}

function harnessCommandText(provider: Provider | undefined, name: string): string {
  if (provider === "claude") return `/${name}`;
  if (provider === "codex") return `$${name} `;
  return `Use skill ${name}: `;
}

function memoryLines(memory: { text: string; notes: string[] } | null): string[] {
  if (!memory) return [];
  if (memory.notes.length) return memory.notes;
  return memory.text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line && line !== "# What this project asked to be remembered");
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback below.
  }
  return false;
}

export default function ContextPanel({
  openFor,
  onHandled,
  provider,
  onSeedTerminal,
}: {
  openFor?: "style" | "voice" | null;
  onHandled?: () => void;
  provider?: Provider;
  onSeedTerminal?: (text: string) => void;
} = {}) {
  const t = usePick();
  const documents = useStore((s) => s.contextDocs);
  const storeProvider = useStore((s) => s.agent?.provider);
  const activeProvider = provider ?? storeProvider;
  const name = agentName(activeProvider);
  const displayName = name === "the agent" ? t("助手", name) : name;
  const kinds = kindsFor(t);
  const stale = useStore((s) => s.contextStale);
  const shown = true;
  const [kind, setKind] = useState<"style" | "voice" | "source">("style");
  const input = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!openFor) return;
    setKind(openFor);
    const timer = window.setTimeout(() => {
      input.current?.click();
      onHandled?.();
    }, 60);
    return () => window.clearTimeout(timer);
  }, [openFor, onHandled]);

  const [memory, setMemory] = useState<{
    text: string;
    notes: string[];
    limit: number;
  } | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [summaries, setSummaries] = useState<{ style: string; voice: string }>({
    style: "",
    voice: "",
  });
  const [editingSummary, setEditingSummary] = useState<{
    kind: "style" | "voice";
    text: string;
  } | null>(null);
  const [syncState, setSyncState] = useState<{
    agents_md: boolean;
    claude_md: boolean;
  } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [syncing, setSyncing] = useState(false);

  const projectId = useStore((s) => s.projectId);
  useEffect(() => {
    if (!shown || !projectId) return;
    let live = true;
    api
      .memory(projectId)
      .then((res) => {
        if (!live) return;
        setMemory(res);
        if (res.sync) {
          setSyncState({
            agents_md: Boolean(res.sync.agents_md),
            claude_md: Boolean(res.sync.claude_md),
          });
        }
      })
      .catch(() => undefined);
    api
      .context(projectId)
      .then((res) => {
        if (!live) return;
        if (res.summaries) setSummaries(res.summaries);
        if (res.sync) {
          setSyncState({
            agents_md: Boolean(res.sync.agents_md),
            claude_md: Boolean(res.sync.claude_md),
          });
        }
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [shown, documents, projectId]);

  const tree = useStore((s) => s.tree);
  const [prompts, setPrompts] = useState<PromptEntry[]>([]);
  useEffect(() => {
    if (!shown || !projectId) return;
    let live = true;
    api
      .prompts(projectId)
      .then((answer) => {
        if (live) setPrompts(answer.prompts);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [shown, projectId, tree]);

  const flashNotice = (msg: string) => {
    setNotice(msg);
    window.setTimeout(() => {
      setNotice((cur) => (cur === msg ? null : cur));
    }, 4500);
  };

  const syncNow = async () => {
    const pid = get().projectId;
    if (!pid || syncing) return;
    setSyncing(true);
    try {
      const res = await api.syncContext(pid);
      setSyncState({
        agents_md: Boolean(res.instructions.agents_md),
        claude_md: Boolean(res.instructions.claude_md),
      });
      await refreshContext(pid);
      flashNotice(
        t(
          `已同步 ${res.commands.commands.length} 条命令到各 Harness` +
            (res.instructions.agents_md ? "，并更新 AGENTS.md / CLAUDE.md。" : "。"),
          `Synced ${res.commands.commands.length} commands to all harnesses` +
            (res.instructions.agents_md ? " and updated AGENTS.md / CLAUDE.md." : "."),
        ),
      );
    } catch (error: any) {
      set({ error: error.message });
    } finally {
      setSyncing(false);
    }
  };

  const copyPrompt = async (promptName: string) => {
    const pid = get().projectId;
    if (!pid) return;
    try {
      await api.copyPrompt(pid, promptName);
      setPrompts((await api.prompts(pid)).prompts);
    } catch (error: any) {
      set({ error: error.message });
    }
  };

  const triggerPrompt = async (promptName: string) => {
    const cmd = harnessCommandText(activeProvider, promptName);
    if (onSeedTerminal) {
      onSeedTerminal(cmd);
      return;
    }
    const ok = await copyText(cmd);
    flashNotice(
      ok
        ? t(`已复制 "${cmd.trim()}"，可粘贴到 ${displayName} 中执行。`, `Copied "${cmd.trim()}" to paste into ${name}.`)
        : t(`请在 ${displayName} 中输入：${cmd.trim()}`, `Type in ${name}: ${cmd.trim()}`),
    );
  };

  const saveMemory = async () => {
    const pid = get().projectId;
    if (!pid || editing === null) return;
    try {
      const saved = await api.setMemory(pid, editing);
      setMemory(saved);
      if (saved.sync) {
        setSyncState({
          agents_md: Boolean(saved.sync.agents_md),
          claude_md: Boolean(saved.sync.claude_md),
        });
      }
      setEditing(null);
    } catch (error: any) {
      set({ error: error.message });
    }
  };

  const saveSummary = async () => {
    const pid = get().projectId;
    if (!pid || !editingSummary) return;
    try {
      const saved = await api.setContextSummary(pid, editingSummary.kind, editingSummary.text);
      setSummaries((prev) => ({ ...prev, [editingSummary.kind]: saved.text }));
      if (saved.sync) {
        setSyncState({
          agents_md: Boolean(saved.sync.agents_md),
          claude_md: Boolean(saved.sync.claude_md),
        });
      }
      setEditingSummary(null);
      if (Array.isArray(saved.stale)) {
        set({ contextStale: saved.stale });
      }
    } catch (error: any) {
      set({ error: error.message });
    }
  };

  const triggerDistill = async (entryKey: "style" | "voice") => {
    const pid = get().projectId;
    if (!pid) return;
    try {
      const res = await api.distill(pid, entryKey);
      if (res.prompt) {
        if (onSeedTerminal) {
          onSeedTerminal(res.prompt);
          return;
        }
        const ok = await copyText(res.prompt);
        flashNotice(
          ok
            ? t(
                `已复制提炼指令，请粘贴到 ${displayName} 中运行，完成后自动同步至 AGENTS.md。`,
                `Copied distillation prompt. Paste it into ${name}; results sync to AGENTS.md automatically.`,
              )
            : res.prompt,
        );
      }
    } catch (error: any) {
      set({ error: error.message });
    }
  };

  const upload = async (files: File[]) => {
    const pid = get().projectId;
    if (!pid || !files.length) return;
    try {
      await api.uploadContext(pid, kind, "", files);
      await refreshContext(pid);
    } catch (error: any) {
      set({ error: error.message });
    }
  };

  const displayedMemory = memoryLines(memory);

  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="context-panel">
      {shown ? (
        <div className="min-h-0 flex-1 overflow-auto pb-2.5">
          {/* Compact cross-harness sync status bar */}
          <div className="nx-reads-sec" data-testid="harness-sync-status">
            <div className="nx-reads-title">
              <span>{t("跨 Harness 通用规范", "Cross-Harness Sync")}</span>
              <Button
                variant="quiet"
                size="inline"
                className="ml-auto"
                data-testid="harness-sync-now"
                disabled={syncing}
                onClick={syncNow}
              >
                {syncing ? t("同步中…", "Syncing…") : t("立即同步", "Sync now")}
              </Button>
            </div>
            <p className="nx-reads-hint">
              {syncState?.agents_md
                ? t(
                    "已写入 AGENTS.md（CLAUDE.md 自动引用 @AGENTS.md），CodeX / Agy / Claude Code / DSH 共用。",
                    "Synced to AGENTS.md (CLAUDE.md imports @AGENTS.md) for CodeX, Agy, Claude Code, and DSH.",
                  )
                : t(
                    "保存记忆或规则后自动创建 AGENTS.md，并在 CLAUDE.md 中引用 @AGENTS.md；命令同步至 .agents/skills/ 与 .claude/commands/。",
                    "AGENTS.md is created automatically once memory or rules are saved (imported by CLAUDE.md). Commands sync to .agents/skills/ and .claude/commands/.",
                  )}
            </p>
            {notice ? (
              <p
                className="mt-1 rounded-mark border border-line bg-surface px-2 py-1 t-micro text-ink"
                data-testid="context-notice"
              >
                {notice}
              </p>
            ) : null}
          </div>

          <div className="nx-reads-sec">
            <div className="nx-reads-title">
              <span>{t(`${displayName} 的记忆`, `What ${name} remembers`)}</span>
              {editing === null && displayedMemory.length ? (
                <span
                  className={`t-micro tabular-nums ml-auto ${
                    memory && memory.text.length > memory.limit * 0.9 ? "text-warn" : "text-ink-3"
                  }`}
                  data-testid="memory-used"
                >
                  {memory?.text.length.toLocaleString("en")} / {memory?.limit.toLocaleString("en")}
                </span>
              ) : null}
              {editing === null ? (
                <Button
                  variant="quiet"
                  size="inline"
                  className={displayedMemory.length ? "ml-2" : "ml-auto"}
                  data-testid="memory-edit"
                  onClick={() => setEditing(memory?.text ?? "")}
                >
                  {t("编辑", "Edit")}
                </Button>
              ) : (
                <span className="nx-reads-hint ml-auto">{t("编辑中", "Editing")}</span>
              )}
            </div>
            {editing === null ? (
              displayedMemory.length ? (
                <ul className="nx-reads-memory" data-testid="memory-text">
                  {displayedMemory.map((note, index) => (
                    <li key={index}>{note}</li>
                  ))}
                </ul>
              ) : (
                <p className="nx-reads-hint">
                  {t(
                    "暂无记录。点击编辑写下长期规范，保存后将自动创建并同步至 AGENTS.md。",
                    "Nothing yet. Click Edit to add standing project notes; saving auto-creates AGENTS.md.",
                  )}
                </p>
              )
            ) : (
              <>
                <TextArea
                  className="t-ui mt-1 w-full resize-none rounded-mark border border-line bg-surface-2 p-2 text-ink outline-none focus:border-pen"
                  rows={6}
                  autoFocus
                  data-testid="memory-editor"
                  placeholder={t(
                    "- 每条规范可单独一行，例如：优先使用国际单位制与 booktabs 三线表",
                    "- One standing rule per line, e.g. Always use SI units and booktabs tables",
                  )}
                  value={editing}
                  onChange={(event) => setEditing(event.target.value)}
                />
                <div className="mt-1 flex items-center gap-2">
                  <Button variant="ghost" data-testid="memory-save" onClick={saveMemory}>
                    {t("保存", "Save")}
                  </Button>
                  <Button variant="quiet" onClick={() => setEditing(null)}>
                    {t("放弃", "Discard")}
                  </Button>
                  <span className="flex-1" />
                  <span
                    className={`t-micro tabular-nums ${
                      memory && editing.length > memory.limit * 0.9
                        ? "text-warn"
                        : "text-ink-3"
                    }`}
                  >
                    {editing.length} / {memory?.limit ?? 8000}
                  </span>
                </div>
              </>
            )}
          </div>

          {kinds.map((entry) => {
            const mine = documents.filter((item) => item.kind === entry.key);
            const summaryKey = entry.key === "style" || entry.key === "voice" ? entry.key : null;
            const summaryValue = summaryKey ? summaries[summaryKey] : "";
            const isEditingThisSummary =
              summaryKey !== null && editingSummary?.kind === summaryKey;

            return (
              <div key={entry.key} className="nx-reads-sec">
                <div className="nx-reads-title">
                  <span>{entry.label}</span>
                  <div className="ml-auto flex items-center gap-2">
                    {summaryKey && !isEditingThisSummary ? (
                      <Button
                        variant="quiet"
                        size="inline"
                        data-testid={`summary-edit-${summaryKey}`}
                        onClick={() =>
                          setEditingSummary({ kind: summaryKey, text: summaryValue })
                        }
                      >
                        {summaryValue ? t("编辑规则", "Edit rules") : t("手写规则", "Write rules")}
                      </Button>
                    ) : null}
                    <Button
                      variant="quiet"
                      size="inline"
                      onClick={() => {
                        setKind(entry.key);
                        input.current?.click();
                      }}
                    >
                      {t("添加", "Add")}
                    </Button>
                  </div>
                </div>
                <p className="nx-reads-hint">{entry.hint(name, displayName)}</p>
                {mine.map((document) => (
                  <div key={document.id} className="nx-reads-file">
                    <DocIcon />
                    <span className="min-w-0 flex-1 truncate">{document.filename}</span>
                    <Pressable
                      className="nx-reads-x"
                      onClick={async () => {
                        const pid = get().projectId;
                        if (!pid) return;
                        await api.removeContext(pid, document.id);
                        refreshContext(pid);
                      }}
                    >
                      {t("移除", "Remove")}
                    </Pressable>
                  </div>
                ))}
                {summaryKey && isEditingThisSummary && editingSummary ? (
                  <div className="mt-1.5">
                    <TextArea
                      className="t-ui w-full resize-none rounded-mark border border-line bg-surface-2 p-2 text-ink outline-none focus:border-pen"
                      rows={5}
                      autoFocus
                      data-testid={`summary-editor-${summaryKey}`}
                      value={editingSummary.text}
                      onChange={(event) =>
                        setEditingSummary({
                          kind: summaryKey,
                          text: event.target.value,
                        })
                      }
                    />
                    <div className="mt-1 flex items-center gap-2">
                      <Button
                        variant="ghost"
                        data-testid={`summary-save-${summaryKey}`}
                        onClick={saveSummary}
                      >
                        {t("保存", "Save")}
                      </Button>
                      <Button variant="quiet" onClick={() => setEditingSummary(null)}>
                        {t("放弃", "Discard")}
                      </Button>
                    </div>
                  </div>
                ) : summaryKey && summaryValue ? (
                  <pre
                    className="mt-1.5 max-h-28 overflow-auto whitespace-pre-wrap rounded-mark border border-line bg-surface px-2 py-1.5 t-micro text-ink-2"
                    data-testid={`summary-preview-${summaryKey}`}
                  >
                    {summaryValue}
                  </pre>
                ) : null}
                {summaryKey && stale.includes(summaryKey) ? (
                  <Button
                    variant="quiet"
                    size="inline"
                    className="mt-1 !text-pen"
                    data-testid={`distill-${summaryKey}`}
                    onClick={() => triggerDistill(summaryKey)}
                  >
                    {onSeedTerminal
                      ? t(`让 ${displayName} 提炼规则`, `Distill with ${name}`)
                      : t("复制提炼指令", "Copy distill prompt")}
                  </Button>
                ) : null}
              </div>
            );
          })}

          <div className="nx-reads-sec" data-testid="prompts-list">
            <div className="nx-reads-title">
              <span>{t("可复用命令", "Reusable commands")}</span>
              <span className="nx-reads-hint ml-auto">prompts/</span>
            </div>
            <p className="nx-reads-hint">
              {t(
                "已同步到 .agents/skills/（CodeX / Agy / DSH）与 .claude/commands/（Claude Code）。",
                "Synced to .agents/skills/ (CodeX, Agy, DSH) and .claude/commands/ (Claude Code).",
              )}
            </p>
            {prompts.length === 0 ? (
              <p className="nx-reads-hint">
                {t(
                  "在 prompts/ 目录下新建 Markdown 文件即可自动同步到全部助手。",
                  "Create a Markdown file in prompts/ to sync a new command to every harness.",
                )}
              </p>
            ) : (
              prompts.map((prompt) => (
                <div
                  key={prompt.name}
                  className="nx-reads-file"
                  data-testid="prompt-entry"
                  data-source={prompt.source}
                  title={prompt.hint}
                >
                  <DocIcon />
                  <span className="t-code-sm min-w-0 flex-1 truncate text-ink">
                    /{prompt.name}
                  </span>
                  <Pressable
                    className="nx-reads-x"
                    data-always
                    data-testid={`prompt-run-${prompt.name}`}
                    onClick={() => triggerPrompt(prompt.name)}
                  >
                    {onSeedTerminal ? t("发送", "Send") : t("复制", "Copy")}
                  </Pressable>
                  {prompt.source === "project" ? (
                    <span className="nx-reads-x" data-always>
                      {t("本项目", "this project's")}
                    </span>
                  ) : (
                    <Pressable
                      className="nx-reads-x"
                      data-always
                      data-testid="prompt-copy"
                      onClick={() => copyPrompt(prompt.name)}
                    >
                      {t("复制到项目", "Copy to project")}
                    </Pressable>
                  )}
                </div>
              ))
            )}
          </div>
          <input
            ref={input}
            type="file"
            multiple
            className="hidden"
            onChange={(event) => {
              const files = Array.from(event.target.files ?? []);
              event.target.value = "";
              upload(files);
            }}
          />
        </div>
      ) : null}
    </div>
  );
}
