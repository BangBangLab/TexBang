// A single mutable store with a subscribe/notify pair, read through
// useSyncExternalStore.  A context-and-reducer tree would re-render the
// editor on every streamed token; this keeps the streaming path cheap and
// lets components subscribe to exactly the slice they draw.

import { useSyncExternalStore } from "react";
import type { PreviewFormat } from "./page-window";
import type { WordHint } from "./panes/locate-word";
import type { QuickInputRule } from "./quick-input";
import type { QuickInputPreviewTarget } from "./quick-input-preview";
import type { Heading } from "./outline";
import { afterReconcile } from "./agent-state";
import { agentChangedScript, resultFrom } from "./script-run";
import { renamePaths, type DocBuild, type Tab } from "./tabs";
export type { DocBuild, Tab };
import { learnKinds } from "./panes/file-kinds";
import { noteHandled, record } from "./errors";
import { pick } from "./i18n";
import { makeProjectResetSlice } from "./store-project-reset";
import { hiddenOf } from "./warning-shape";
import type { ActiveAgentPresence, ProjectRole } from "./lab/api";
import api, {
  clientId,
  type AgentSession,
  countOf,
  limitsOf,
  engineOf,
  shellEscapeOf,
  type CompileResult,
  type Engine,
  type ShellEscape,
  type Member,
  type ContextDocument,
  type Diagnostic,
  type ScriptLive,
  type SymbolKind,
  type ScriptResult,
  type ProjectSummary,
  type TrashEntry,
  type CommentThread,
  type TreeNode,
  type Version,
} from "./api";

export type ChatItem =
  | {
      kind: "user"; id: string; text: string; at: number;
      /** Pushed by the tab that typed it, before the server has confirmed
       *  the turn started. `turn_start` clears it. A tab that did *not*
       *  ask has no such bubble, which is how it knows to push one: the
       *  question used to be added only by the asking tab, so in every
       *  other window a collaborator's answer appeared with no question
       *  above it, and a reload made it vanish because the server had it
       *  all along. */
      pending?: boolean;
      /** Display name of the lab member who asked in a multi-user thread. */
      askedBy?: string;
    }
  | { kind: "claude"; id: string; text: string; at: number; streaming: boolean }
  | {
      /** A turn the agent began without anyone here asking: a message
       *  from another Claude session, a notice, a scheduled prompt.
       *  `label` says where it came from, `name` is the sender's name
       *  within it, and `text` is the message, which the panel folds. */
      kind: "injected"; id: string; label: string; name: string; text: string; at: number;
    }
  | {
      kind: "edit";
      id: string;
      path: string;
      before: string;
      after: string;
      added: number;
      removed: number;
      state: "live" | "reverted";
      /** Lines cut from above `before` and `after` when the transcript was
       *  compacted, which an old edit keeps only its changed lines of; the
       *  line in the file is the line in them plus this. */
      fromLine?: number;
    }
  | {
      kind: "permission";
      id: string;
      tool: string;
      /** The tool call this card is about, so the panel can draw the two
       *  as one event. Without it the command appeared twice, and the tool
       *  row above said "Ran" while the card below was still asking. */
      toolId: string;
      rule: string;
      headline: string;
      detail: string;
      consequence: string;
      /** Which rule put this card up, when the answer is not simply "this
       *  app asks".  Empty unless auto mode is on and something held the
       *  call back anyway, which is the case that reads as the switch not
       *  working. */
      reason: string;
      at: number;
      /** `expired` is a card nobody answered before the fence gave up on
       *  it. The replay marks an undecided card denied, which is right
       *  about the outcome and wrong about who decided: "Denied" says the
       *  writer looked at this and said no. */
      decision?:
        | "allow" | "always" | "conversation" | "deny" | "auto" | "expired";
      /** Consecutive identical records are shown once, with a count. Only
       *  ever set on a card that has been decided: two questions are not
       *  one question. */
      repeats?: number;
    }
  | {
      kind: "tool";
      id: string;
      name: string;
      summary: string;
      /** Consecutive identical calls are shown once, with a count. */
      repeats?: number;
      /** How long the call took, once it has come back.  Undefined while
       *  it is still running, and after a reload of a turn whose start
       *  this install never saw. */
      ms?: number;
      /** False for a call that failed.  A tool that gave up used to look
       *  exactly like one that was still working. */
      ok?: boolean;
      /** The permission card about this call, folded in by `tidy` so the
       *  two are drawn as one event rather than as two rows repeating the
       *  same command. Set only in the tidied list, never by the store. */
      card?: Extract<ChatItem, { kind: "permission" }>;
    }
  /** The model's own plan for the turn, replaced in place as it revises it.
   *
   *  Not a transcript entry: it is the turn's progress and it goes when the
   *  turn does.  `TodoWrite` was in the hidden-tools set as plumbing, so
   *  the one thing the agent writes to say what it intends to do next was
   *  arriving on the wire and being thrown away. */
  | {
      kind: "plan";
      id: string;
      items: { text: string; state: "pending" | "active" | "done" }[];
    }
  | { kind: "notice"; id: string; text: string; tone: "error" | "plain" | "continued" }
  /** The CLI summarized the conversation to make room. `before` and
   *  `after` are how full it was, in per cent of the window; `after` is
   *  known only when the turn ends. */
  | { kind: "compacted"; id: string; before: number | null; after: number | null; at: number }
  /** A call a turn from outside NextTex wanted, which the project's
   *  position would have asked about, refused without a card because
   *  nobody here may be there to answer one. */
  | { kind: "refused"; id: string; tool: string; headline: string; detail: string; at: number }
  /** A page the agent published, served by NextTex behind its sign-in. */
  | { kind: "page"; id: string; name: string }
  /** A full stop. Written by the transcript when a turn finishes, so the
   *  replay can tell an interrupted turn from a finished one rather than
   *  guessing from the shape of the last row. Never rendered. */
  | { kind: "turn_end"; id: string };

/** An open file.
 *
 *  There is no `dirty` here any more.  It meant "typed but not yet written",
 *  which was a real state while a save was a debounced HTTP request; a
 *  keystroke now goes into the shared document as it is made, so the flag
 *  was false at every moment anyone could have looked at it, and the dot it
 *  drew could never appear. */
const NO_BUILD: DocBuild = {
  compiling: false, stale: false, result: null, pdfStamp: 0,
};

/** One other person in this project.  Mirrors `Presence` in collab.ts,
 *  declared here so the store does not drag Yjs into the entry bundle just
 *  to name a type. */
export type Collaborator = {
  clientId: number;
  name: string;
  colour: string;
  path: string;
  line: number;
  active: boolean;
};

export type State = {
  ready: boolean;
  projects: ProjectSummary[];
  projectId: string | null;
  projectName: string;
  tree: TreeNode | null;
  tabs: Tab[];
  activePath: string | null;
  // What the editor should show, and where to put the caret.  Routing this
  // through state rather than a method call means opening a file works
  // whether or not the editor has finished mounting -- which it has not,
  // the first time a project opens.
  pendingOpen: {
    path: string;
    line?: number;
    /** From a double-click on the typeset page: the word that was under
     *  the pointer, used to place the cursor exactly, with what the page
     *  could say about the line it sat in. */
    word?: string | WordHint;
    /** False when the agent is saying where it is about to write, rather
     *  than the writer asking to be taken somewhere. The pane scrolls and
     *  the range flashes; the caret stays where they put it. */
    steal?: boolean;
    /** A queued jump can outlive the reader's Follow session while a file opens. */
    isCurrent?: () => boolean;
    quickInput?: { rule: QuickInputRule; target: QuickInputPreviewTarget; showSource: () => void };
    nonce: number;
  } | null;
  /** A file the tree should open its folders to, focus and flash.
   *
   *  Routed through state for the reason `pendingOpen` is: the tree is the
   *  only thing that knows which of its folders are shut, and the gesture
   *  that makes a file can come from somewhere else entirely -- duplicating
   *  from the tab strip lands a copy that would otherwise be inside a
   *  collapsed folder, which from where the writer is sitting is a menu
   *  item that did nothing.  The nonce is what makes revealing the same
   *  path twice running two events rather than one. */
  revealInTree: { path: string; nonce: number } | null;
  /** What is highlighted in the editor right now. Read when a question is
   *  sent, so the agent is told what "this paragraph" means without having
   *  to ask -- and kept here rather than in the editor because the composer
   *  is in a different pane. Null when nothing is selected. */
  selected: {
    path: string;
    text: string;
    fromLine: number;
    toLine: number;
  } | null;
  // Set while the editor is showing an old version of a file, read-only.
  viewing: { path: string; sha: string; version: Version } | null;
  history: Version[];
  trash: TrashEntry[];
  /** Every comment thread in the project, open and resolved, in document
   *  order. Refreshed on `comments_changed`. */
  comments: CommentThread[];
  /** The thread whose card is open in the editor, if any. */
  openThread: string | null;
  /** The script on the preview strip, if one is: the `.py` in front of
   *  the editor, or the one last run.  One at a time, and this window's
   *  own, never the server's strip: a script tab is where a run's output
   *  is read, and another window's script is not this window's reading. */
  script: {
    path: string;
    running: boolean;
    result: ScriptResult | null;
    /** What the run in flight has printed so far, appended as it
     *  arrives; null between runs.  The done frame replaces it with the
     *  whole result. */
    live: ScriptLive | null;
    /** The agent changed the script since its last failed run here, so
     *  the pane offers a rerun rather than running it on its own. */
    changedByAgent: boolean;
  } | null;
  /** The Markdown file on the preview strip, if one is: the `.md` in
   *  front of the editor, or the one last in front.  One at a time and
   *  this window's own, like the script tab, and for the same reason: a
   *  rendering is read beside the file being typed, and another window's
   *  file is not this window's reading. */
  markdown: { path: string } | null;
  /** What the editor holds for the Markdown file in front, published by
   *  the editor a moment behind the keyboard; the pane renders it.  Kept
   *  apart from `markdown` so closing the tab does not stop the text and
   *  the text arriving does not reopen the tab. */
  markdownSource: { path: string; text: string } | null;
  /** Which of the three the preview pane draws: the document in front,
   *  the script tab, or the Markdown tab.  Running a script always brings
   *  the script forward; clicking a document tab puts the page back
   *  without closing it. */
  previewShowing: "document" | "script" | "markdown";
  previewFormat: PreviewFormat;
  /** Which documents are previewed, in tab order, main first. */
  previews: string[];
  /** The tab in front.  It builds first and waits the shorter debounce. */
  activePreview: string;
  /** Documents that could be previewed and are not yet. */
  candidates: string[];
  /** Which documents read a given file, so a keystroke can mark the right
   *  previews stale without waiting for the server to say so. */
  owners: Record<string, string[]>;
  /** Per document build state.  Replaced wholesale rather than mutated, so
   *  a component selecting one document's entry is not re-rendered when
   *  another document builds. */
  builds: Record<string, DocBuild>;
  /** Diagnostics kept per document and merged into `diagnostics`.  Keeping
   *  one list would have each build erase the other document's errors twice
   *  per debounce. */
  diagnosticsByDoc: Record<string, Diagnostic[]>;
  compiling: boolean;
  /** Whether an explicit manual build (Rebuild / Ctrl-S) is in flight for the
   *  visible preview document. */
  manualCompiling: boolean;
  /** Per-document compiling flags combining authoritative SSE state and
   *  in-flight manual build requests. */
  compilingDocs: Record<string, boolean>;
  /** Whether the preview is older than the source: something has been
   *  edited since the last build started.  It is a resting state, not a
   *  transient -- with `compile as you type` off, a document sits here
   *  until the writer asks for a build. */
  stale: boolean;
  compile: CompileResult | null;
  diagnostics: Diagnostic[];
  lint: Diagnostic[];
  pdfStamp: number;
  /** Bumped whenever the project's own word list changes. The editor holds
   *  the list and the settings sheet edits it, and they are in different
   *  trees: without this, forgetting a word left the underline off until
   *  the tab was reloaded, which reads as the control not working. */
  dictionaryStamp: number;
  /** Bumped by the shortcut that opens a file by name. The filter row is
   *  in the file tree and the key is global, and a nonce is how one tells
   *  the other to take focus without either owning the other's state. */
  focusTreeSearch: number;
  /** Which diagnostic the drawer has selected, by key rather than by
   *  index. In the store rather than in the drawer because F8 steps
   *  through them from anywhere, including with the drawer shut. */
  selectedDiagnostic: string | null;
  chat: ChatItem[];
  thinking: boolean;
  /** What the agent is doing at this moment, and since when.
   *
   *  Set from the events rather than guessed at: the panel used to walk the
   *  whole transcript backwards on every render to work this out, which is
   *  twenty walks a second while an answer streams, and it could not tell a
   *  finished call from a running one because nothing said a call had
   *  finished.  `since` is a browser clock and is only ever used to
   *  subtract, so a difference between the two machines does not matter. */
  activity: {
    kind: "tool" | "thinking" | "writing";
    /** The tool call this belongs to, so its completion can clear it. */
    id: string;
    name: string;
    label: string;
    since: number;
  } | null;
  awaitingPermission: boolean;
  /** The Claude session behind the open project, as the column's foot and
   *  the Session view show it: its name, remote control, how full the
   *  conversation is and the plan's limits. Null until it has been asked
   *  for, and `available: false` for an agent without one. */
  session: AgentSession | null;
  /** The project paths Claude has edited in the turn that is running,
   *  emptied when the next turn starts.  The source strip draws the pen
   *  underline on their tabs while `thinking` holds. */
  turnEdits: string[];
  /** Where the permission control is, of its three positions.
   *
   *  `ask` cards every shell call, every network call and every write that
   *  leaves the writing, and is the only complete fence. `project` runs the
   *  work silently, including the piped and chained commands that used to
   *  card, and still asks about what the fence can see leaving the writing
   *  or leaving the machine. `all` asks about nothing. */
  mode: "ask" | "project" | "all";
  git: {
    repository: boolean;
    branch: string;
    ahead: number;
    behind: number;
    remote: string;
    changes: { state: string; path: string }[];
    /** A merge a terminal left unfinished, and the paths still in conflict. */
    merging?: boolean;
    conflicts?: string[];
    /** The commit a detached head is at, or "" on a branch. */
    detached?: string;
    /** Whether latexdiff is here (Q-048). */
    latexdiff?: boolean;
    gh: boolean;
    ghReason: string;
  } | null;
  contextDocs: ContextDocument[];
  contextStale: string[];
  /** The three per-project switches from the settings card. */
  settings: {
    autocompile: boolean;
    markErrors: boolean;
    markWarnings: boolean;
    /** "" is the default engine, pdflatex; a `% !TeX program` line in
     *  the document wins over this either way. */
    engine: Engine | "";
    /** The project's request for shell escape and this machine's answer,
     *  in one word, since the interface only ever asks "is there a
     *  question to draw" and "is it on". */
    shellEscape: ShellEscape;
    /** The submission check's two venue facts: a page count the build
     *  must not exceed, 0 for none, and whether an author's name on the
     *  page is a finding; and whether the venue wants PDF/A. */
    pageLimit: number;
    blind: boolean;
    pdfa: boolean;
    /** The spelling language: "" to follow the preamble, "en", or one of
     *  the four whose lists are fetched. */
    language: string;
    /** Word limits by heading title, which the Sections drawer counts
     *  against. */
    wordLimits: Record<string, number>;
    /** Whether the project's history keeps every version rather than
     *  thinning old ones; off by default. */
    keepAllVersions: boolean;
    /** What a share leaves out, as `nexttex.toml` lists it, and whether
     *  build folders and TeX's leftovers are left out as well. */
    notShared: string[];
    notSharedDefaults: boolean;
    /** Warnings each document's builds leave out, document to shapes, as
     *  `nexttex.toml` lists them; see `hidden-warnings.ts`. */
    hiddenWarnings: Record<string, string[]>;
  };
  /** Which optional tools the machine has, fetched once per load; null
   *  until it answers.  The download menu and the submission panel read
   *  it to offer only what will work. */
  tools: Record<string, boolean> | null;
  /** A folder-read in flight, or the one that just finished. */
  library: import("./api").LibraryProgress | null;
  /** Each citation key whose paper is a PDF on disk, for the hover card
   *  and the typeset bibliography; see `paper-open.ts`. */
  paperPdfs: Record<string, import("./api").PaperLink>;
  /** The server's count of answers, so the newest is kept. */
  paperPdfsVersion: number;
  /** Set only on an install started with `--instance`: a second NextTex
   *  on the same machine, which has to be tellable from the first. */
  instance: string;
  /** Which agent this instance uses, and whether it is ready.  Named
   *  `agent` rather than `claude` since there are three answers now, one
   *  of which is that there is deliberately no agent at all. */
  agent: {
    provider: import("./agent-name").Provider;
    ready: boolean;
    authMode?: "account" | "api_key" | "";
    source?: string;
    model?: string;
    baseUrl?: string;
    keyTail?: string;
    accountLabel?: string;
    email?: string;
    plan?: string;
  } | null;
  cursor: { line: number; column: number };
  /** The path whose EditorState is installed in the view, which is the
   *  document a keystroke reaches.  Not the same fact as the tab in front:
   *  a tab is drawn from the strip's state the moment it is opened, while
   *  the view keeps the file it had until the shared document for the new
   *  one has arrived.  Written by `afterSwap` alone, so it follows every
   *  swap and nothing else, and rendered on the editor host as
   *  `data-shown` because that gap is otherwise invisible from outside.
   *  Null with no file open, and, while an old version is on screen, the
   *  path that version belongs to. */
  shownPath: string | null;
  /** How many lines the file in the editor has. Only the word count reads
   *  it, for a section that runs to the end of the file: the outline knows
   *  where every section starts and nothing else knows where the last one
   *  stops. */
  lineCount: number;
  /** The project's folder on the machine running NextTex, as the open
   *  payload gives it, for Copy path. */
  projectRoot: string;
  /** The section list of whatever the editor is showing, parsed from the
   *  buffer on the same debounce as the save.  Empty with no file open. */
  outline: Heading[];
  /** A label, key or macro the writer asked about from the editor: the
   *  search panel lists its references and offers the rename.  A nonce,
   *  since the same name can be asked for twice. */
  symbolRequest: { kind: SymbolKind; name: string; rename: boolean; nonce: number } | null;
  words: number | null;
  /** Who else is in this project, and where they are looking. */
  collaborators: Collaborator[];
  /** Whether this browser is joined to the shared documents. */
  connection: "live" | "connecting" | "offline";
  /** The server was updated under this tab; see `server-version.ts`. */
  outdated: boolean;
  /** This install's peer id, so a version can tell whose it is. Empty until
   *  a project has been shared, which is when it starts mattering. */
  peerId: string;
  /** Whether the last attempt to read this panel's data failed, as opposed
   *  to succeeding and finding nothing. Storing a failure as an empty list
   *  is how "I could not ask" becomes "there is nothing", which for the
   *  git panel means offering to set up a backup the project already has. */
  historyFailed: boolean;
  /** The files whose history last gained a version, from the server's
   *  `history_changed`, with a stamp so the same files twice still
   *  count.  The panel refreshes on it rather than on the next build,
   *  which for a `.md` never comes. */
  historyChanged: { paths: string[]; at: number } | null;
  trashFailed: boolean;
  gitFailed: boolean;
  /** The share, as the server sees it: who is a member and whose link is
   *  up. Polled on open and pushed by `collab_peers` when a link comes or
   *  goes. Not the same question as `connection`, which is this browser's
   *  socket to its own server, and the two must never be drawn as one
   *  thing. */
  share: { shared: boolean; me: string; members: Member[]; removed?: boolean } | null;
  /** Bumped by every `collab_peers` event, so an answer fetched before one
   *  arrived can tell it is older and leave the store alone. */
  shareVersion: number;
  /** A project whose folder went away from under it while it was open.
   *  Shown once on the projects screen, where the row already says the
   *  folder is missing but not why the editor just closed. */
  lostFolder: { name: string; shared: boolean } | null;
  error: string | null;
  /** A spelling list on its first way to this machine, said once in the
   *  status strip: "Fetching the German word list, 1.1 MB, once". */
  spellingNote: string | null;
  notices: Notice[];
  /** Lab multi-user project role & real-time external Agent presence. */
  projectRole: ProjectRole;
  canEdit: boolean;
  membersVersion: number;
  activeAgents: ActiveAgentPresence[];
  activeConversationId: string | null;
  conversationsVersion: number;
};

const state: State = {
  ready: false,
  projects: [],
  projectId: null,
  projectName: "",
  tree: null,
  tabs: [],
  activePath: null,
  pendingOpen: null,
  revealInTree: null,
  selected: null,
  viewing: null,
  history: [],
  trash: [],
  comments: [],
  openThread: null,
  script: null,
  markdown: null,
  markdownSource: null,
  previewShowing: "document",
  previewFormat: "pdf",
  previews: [],
  activePreview: "",
  candidates: [],
  owners: {},
  builds: {},
  diagnosticsByDoc: {},
  compiling: false,
  manualCompiling: false,
  compilingDocs: {},
  stale: false,
  compile: null,
  diagnostics: [],
  lint: [],
  pdfStamp: 0,
  dictionaryStamp: 0,
  focusTreeSearch: 0,
  selectedDiagnostic: null,
  chat: [],
  thinking: false,
  turnEdits: [],
  activity: null,
  awaitingPermission: false,
  session: null,
  mode: "ask",
  git: null,
  instance: "",
  contextDocs: [],
  contextStale: [],
  settings: {
    autocompile: true, markErrors: true, markWarnings: false, engine: "", shellEscape: "off",
    pageLimit: 0, blind: false, pdfa: false, language: "", wordLimits: {},
    keepAllVersions: false,
    notShared: [],
    notSharedDefaults: true,
    hiddenWarnings: {},
  },
  tools: null,
  agent: null,
  library: null,
  paperPdfs: {},
  paperPdfsVersion: 0,
  cursor: { line: 1, column: 1 },
  shownPath: null,
  lineCount: 1,
  projectRoot: "",
  outline: [],
  symbolRequest: null,
  collaborators: [],
  connection: "connecting",
  outdated: false,
  peerId: "",
  historyFailed: false,
  historyChanged: null,
  trashFailed: false,
  gitFailed: false,
  share: null,
  shareVersion: 0,
  lostFolder: null,
  words: null,
  error: null,
  spellingNote: null,
  notices: [],
  projectRole: "owner",
  canEdit: true,
  membersVersion: 0,
  activeAgents: [],
  activeConversationId: null,
  conversationsVersion: 0,
};

const listeners = new Set<() => void>();
let snapshot: State = { ...state };

function commit() {
  snapshot = { ...state };
  for (const listener of listeners) listener();
}

/** One thing that went wrong, with an identity of its own. */
export type Notice = { id: number; text: string };

let noticeCounter = 0;

/** How many writes one task may make before the store says so.
 *
 *  React stops a render loop after fifty nested updates with error #185,
 *  "Maximum update depth exceeded", and its stack names only its own
 *  `useSyncExternalStore` listener, never the component or effect that kept
 *  writing. That is all the two loops logged on 29 October and 13 November
 *  2026 could say, and neither was reproduced. A burst of writes like that
 *  is recorded here, once a page, with the keys written and the stack of
 *  the write that crossed the line, so the next one names its writer.
 */
export const WRITE_BURST = 40;
let burst = 0;
let burstKeys = new Set<string>();
let burstSaid = false;

function endBurst(): void {
  burst = 0;
  burstKeys = new Set();
}

/** Count one write, and say so once a page when a task makes too many. */
export function countWrite(keys: string[]): void {
  if (burst === 0) setTimeout(endBurst, 0);
  burst += 1;
  for (const key of keys) burstKeys.add(key);
  if (burst > WRITE_BURST && !burstSaid) {
    burstSaid = true;
    record(
      "error",
      `store written ${burst} times in one task: ${[...burstKeys].sort().join(", ")}`,
      new Error("store write burst").stack ?? "",
    );
  }
}

export function set(patch: Partial<State>) {
  countWrite(Object.keys(patch));
  // `error` is a single string and thirty call sites write to it, so a
  // second failure used to erase the first without a word: two uploads
  // refused, one message. Keeping the write API and turning it into a queue
  // here is what lets all thirty stay as they are.
  if (typeof patch.error === "string" && patch.error && patch.notices === undefined) {
    noticeCounter += 1;
    const notice = { id: noticeCounter, text: patch.error };
    // The same message twice in a row is one event to a reader, not two.
    const already = state.notices[state.notices.length - 1];
    if (!already || already.text !== notice.text) {
      patch = { ...patch, notices: [...state.notices, notice] };
    }
  } else if (patch.error === null && patch.notices === undefined) {
    patch = { ...patch, notices: [] };
  }
  // The tree carries what the server read in each file's bytes, which is
  // the only answer to whether a `.out` is text; the registry takes it here
  // so every pane asking by path hears it before anything renders.
  if (patch.tree !== undefined && patch.tree !== state.tree) learnKinds(patch.tree);
  Object.assign(state, patch);
  commit();
}

/** Take one notice off the stack, leaving the others.
 *
 *  `error` follows the stack: the last notice still standing, or nothing.
 *  It used to keep the text of the notice just dismissed while others
 *  remained, which nothing rendered, but a reader of `s.error` would have
 *  been told about a failure the writer had already put away. */
export function dismissNotice(id: number) {
  const left = state.notices.filter((notice) => notice.id !== id);
  set({ notices: left, error: left.length ? left[left.length - 1].text : null });
}

export function get(): State {
  return state;
}

/** Be told of every change, outside React: for a class component, such as
 *  an error boundary, that watches the connection. Returns the unsubscribe. */
export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useStore<T>(select: (s: State) => T): T {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => select(snapshot),
  );
}

// ---------------------------------------------------------------------------
// Chat

let counter = 0;
const nextId = () => `item-${Date.now().toString(36)}-${counter++}`;

/** Rebuild the panel from what the server kept.
 *
 *  The model resumes its own memory of the conversation from disk, so the
 *  window has to as well -- otherwise the agent refers to work the writer
 *  cannot see.  The chips and permission records are also the audit trail
 *  of what an assistant did to the document, which is not session state. */
export function replayTranscript(items: any[], options: { running?: boolean } = {}) {
  const chat = chatFromTranscript(items, options);
  // A turn still running whose words had begun: the rest of them goes on
  // into the same message, as it would have without the reload.
  const last = chat[chat.length - 1];
  streamingId = options.running && last?.kind === "claude" && last.streaming ? last.id : null;
  streamBuffer = "";
  set({ chat, awaitingPermission: false });
}

/** A transcript's rows as the panel's own items, with nothing set.
 *
 *  The pure half of the replay, because a past conversation is drawn from
 *  the same rows and must not touch the store: the live conversation is
 *  what the store holds, and reading an old one has to leave it exactly
 *  where it was. */
export function chatFromTranscript(items: any[], options: { running?: boolean } = {}): ChatItem[] {
  const chat: ChatItem[] = [];
  for (const item of items) {
    const at = item.at ?? Date.now();
    if (item.kind === "user") {
      chat.push({
        kind: "user",
        id: nextId(),
        text: item.text ?? "",
        at,
        ...(item.askedBy ? { askedBy: String(item.askedBy) } : {}),
      });
    } else if (item.kind === "compacted") {
      chat.push({
        kind: "compacted", id: nextId(),
        before: typeof item.beforePercent === "number" ? item.beforePercent : null,
        after: typeof item.afterPercent === "number" ? item.afterPercent : null, at,
      });
    } else if (item.kind === "page") {
      chat.push({ kind: "page", id: nextId(), name: item.name ?? "" });
    } else if (item.kind === "refused") {
      chat.push({
        kind: "refused", id: nextId(), tool: item.tool ?? "",
        headline: item.headline ?? "", detail: item.detail ?? "", at,
      });
    } else if (item.kind === "injected") {
      chat.push({
        kind: "injected", id: nextId(), label: item.label ?? "",
        name: item.name ?? "", text: item.text ?? "", at,
      });
    } else if (item.kind === "claude") {
      chat.push({
        kind: "claude", id: nextId(), text: item.text ?? "", at,
        // `live` is the part of an answer the server has not yet written
        // down because the turn is still saying it.
        streaming: Boolean(options.running && item.live),
      });
    } else if (item.kind === "tool") {
      chat.push({
        kind: "tool", id: item.id || nextId(), name: item.name ?? "",
        summary: summariseTool(item.name ?? "", item.input),
        ms: typeof item.ms === "number" ? item.ms : undefined,
        ok: item.ok !== false,
      });
    } else if (item.kind === "edit") {
      const { added, removed } = countDiff(item.before ?? "", item.after ?? "");
      chat.push({
        kind: "edit", id: item.id || nextId(), path: item.path ?? "",
        before: item.before ?? "", after: item.after ?? "", added, removed,
        state: item.state === "reverted" ? "reverted" : "live",
        fromLine: typeof item.from_line === "number" ? item.from_line : undefined,
      });
    } else if (item.kind === "permission") {
      chat.push({
        kind: "permission", id: item.id || nextId(), tool: item.tool ?? "",
        toolId: item.toolId ?? "",
        rule: item.rule ?? "", headline: item.headline ?? "",
        detail: item.detail ?? "", consequence: item.consequence ?? "",
        reason: item.reason ?? "", at,
        decision: item.decision,
      });
    } else if (item.kind === "notice") {
      // The tone travels now.  Every notice written before the transcript
      // recorded one came from an `error` event, so an absent tone is red.
      chat.push({
        kind: "notice", id: nextId(), text: item.text ?? "",
        tone: item.tone === "plain" || item.tone === "continued" ? item.tone : "error",
      });
    } else if (item.kind === "turn_end") {
      chat.push({ kind: "turn_end", id: nextId() });
    }
  }
  // A permission still unanswered when the window closed can never be
  // answered now: the turn waiting on it is gone.
  for (const item of chat) {
    if (item.kind === "permission" && !item.decision) item.decision = "deny";
  }
  // A question with no answer after it, and no notice explaining why.  This
  // is what a turn looks like when the server stopped underneath it --
  // which NextTex can now do to itself, since it installs its own updates
  // and restarts.  Without this the update feature and the agent feature
  // are quietly at odds: the transcript would reopen mid-sentence with
  // nothing saying so.
  // Not while the server says a turn is running: the open end is that
  // turn, and a reload mid-answer was told NextTex had restarted.
  if (!options.running && danglingTurn(chat)) {
    chat.push({
      kind: "notice",
      id: nextId(),
      text: pick(
        "TexBang 重启时该回复被中断。",
        "That answer was interrupted when TexBang restarted.",
      ),
      tone: "error",
    });
  }
  return chat;
}

/** Whether a transcript stops in the middle of a turn.
 *
 *  The last item, and only the last: a turn that reached an end finishes
 *  with prose or with a notice saying why it did not.  The incident this
 *  exists for ended `[user, claude, tool]` -- a sentence, a file read, and
 *  then nothing -- so looking for the nearest `claude` going backwards
 *  would find the sentence and conclude the turn was fine.
 */
function danglingTurn(chat: ChatItem[]): boolean {
  // A turn that ended says so, and the record carries it. This used to be
  // guessed from the shape of the last row, which is wrong in both
  // directions: a turn whose last act was an edit, which is the ordinary
  // shape of a turn that did exactly what it was asked, came back marked
  // interrupted; and a turn cut off mid-sentence came back looking
  // finished, because a half-written `claude` message is still one.
  //
  // A record written before this existed has no `turn_end` in it at all,
  // so the old shape test is kept for those: an old transcript reads as it
  // always did rather than as one long interruption.
  // The line saying a past conversation was continued belongs to no turn:
  // it follows the last turn's end, and read as that turn's last row it
  // called a finished conversation interrupted.
  const turns = chat.filter((item) => !(item.kind === "notice" && item.tone === "continued"));
  const last = turns[turns.length - 1];
  if (!last) return false;
  if (turns.some((item) => item.kind === "turn_end")) return last.kind !== "turn_end";
  return last.kind === "user" || last.kind === "tool" || last.kind === "edit";
}

export function pushChat(item: ChatItem) {
  state.chat = [...state.chat, item];
  commit();
}

function updateChat(id: string, patch: Partial<ChatItem>) {
  state.chat = state.chat.map((item) =>
    item.id === id ? ({ ...item, ...patch } as ChatItem) : item,
  );
  commit();
}

/** Streamed text is appended to the open Claude message, or starts one. */
let streamingId: string | null = null;
let streamBuffer = "";
let streamTimer: number | null = null;

function flushStream() {
  if (!streamingId || !streamBuffer) return;
  const id = streamingId;
  const chunk = streamBuffer;
  streamBuffer = "";
  // The message being streamed into is the last one in the list -- anything
  // else arriving ends the text first.  Searching from the end and copying
  // the array is a memcpy of pointers; the map this replaced ran a closure
  // and a comparison over every item in the transcript, twenty times a
  // second, for the whole of a long answer.
  let index = state.chat.length - 1;
  while (index >= 0 && state.chat[index].id !== id) index -= 1;
  const item = index >= 0 ? state.chat[index] : null;
  if (!item || item.kind !== "claude") return;
  const next = state.chat.slice();
  next[index] = { ...item, text: item.text + chunk };
  state.chat = next;
  commit();
}

function appendText(text: string) {
  if (!streamingId) {
    streamingId = nextId();
    pushChat({
      kind: "claude",
      id: streamingId,
      text: "",
      at: Date.now(),
      streaming: true,
    });
  }
  streamBuffer += text;
  // ~50ms batches: the spec asks for text landing in visible chunks rather
  // than a per-token repaint, and this is also what keeps the editor from
  // re-rendering sixty times a second during a long answer.
  if (streamTimer === null) {
    streamTimer = window.setTimeout(() => {
      streamTimer = null;
      flushStream();
    }, 50);
  }
}

function endText() {
  if (streamTimer !== null) {
    window.clearTimeout(streamTimer);
    streamTimer = null;
  }
  flushStream();
  if (streamingId) updateChat(streamingId, { streaming: false } as any);
  streamingId = null;
}

/** The first line where two versions of a file diverge.
 *
 *  Not a real diff: it is where to put the caret so the writer is looking
 *  at what changed, which is the first difference either way. */
export function firstChangedLine(before: string, after: string): number {
  const a = before.split("\n");
  const b = after.split("\n");
  for (let index = 0; index < Math.max(a.length, b.length); index += 1) {
    if (a[index] !== b[index]) return index + 1;
  }
  return 1;
}

/** The first column of `line` (1-based) where `after` differs from
 *  `before`, 0 when the line is new or the same. */
export function firstChangedColumn(before: string, after: string, line: number): number {
  const was = before.split("\n")[line - 1];
  const now = after.split("\n")[line - 1] ?? "";
  if (was === undefined) return 0;
  let at = 0;
  while (at < now.length && at < was.length && now[at] === was[at]) at += 1;
  return at === now.length && at === was.length ? 0 : at;
}

export function countDiff(before: string, after: string) {
  const a = before.split("\n");
  const b = after.split("\n");
  const seen = new Map<string, number>();
  for (const line of a) seen.set(line, (seen.get(line) ?? 0) + 1);
  let added = 0;
  for (const line of b) {
    const count = seen.get(line) ?? 0;
    if (count > 0) seen.set(line, count - 1);
    else added += 1;
  }
  let removed = 0;
  for (const count of seen.values()) removed += count;
  return { added, removed };
}

// ---------------------------------------------------------------------------
// The event stream

let source: EventSource | null = null;

/** The most recent build the server has told us about, per document.  A
 *  cancelled build's result arrives after its replacement has already
 *  started, so the id is what tells a result about the current build from a
 *  result about one that has been superseded.
 *
 *  Per document, because a shared counter would let a build of the
 *  supplementary information invalidate the main document's pending result,
 *  and main's status dot would breathe for ever. */
const builds = new Map<string, number>();
/** Ref-counted manual build requests in flight per document. Kept private so
 *  panes consume semantic booleans (`compiling`, `manualCompiling`,
 *  `compilingDocs`) rather than internal request counts. */
const manualBuilds = new Map<string, number>();

function nextCompilingDocs(source: Record<string, DocBuild>): Record<string, boolean> {
  const next: Record<string, boolean> = {};
  for (const [name, row] of Object.entries(source)) {
    if (row.compiling) next[name] = true;
  }
  for (const [name, count] of manualBuilds) {
    if (count > 0) next[name] = true;
  }
  const prev = state.compilingDocs ?? {};
  const nextKeys = Object.keys(next);
  if (nextKeys.length === Object.keys(prev).length && nextKeys.every((k) => prev[k])) {
    return prev;
  }
  return next;
}

/** Reset every project-scoped store field and module-level build/stream cache
 *  when switching or reopening a project. */
export function resetProjectState(overrides: Partial<State> = {}) {
  builds.clear();
  manualBuilds.clear();
  if (streamTimer !== null) {
    window.clearTimeout(streamTimer);
    streamTimer = null;
  }
  streamingId = null;
  streamBuffer = "";
  set({
    ...makeProjectResetSlice(),
    ...overrides,
  });
}

/** Switch the visible preview document and immediately project its build,
 *  diagnostics, stale flag, and PDF stamp onto top-level store fields. */
export function setActivePreview(path: string, patch: Partial<State> = {}) {
  syncVisible({ ...patch, activePreview: path });
}

/** Copy the visible document's build state onto the top-level fields.
 *
 *  Those fields are read by the status strip, the diagnostics drawer, the
 *  file view and the history panel, none of which has any business knowing
 *  a project can have several documents. One writer keeps them honest, and
 *  it is the reason none of those four files had to change. */
function syncVisible(patch: Partial<State> = {}) {
  const showing = (patch.activePreview ?? state.activePreview) || "";
  const source = { ...state.builds, ...(patch.builds ?? {}) };
  const current = source[showing] ?? NO_BUILD;
  const manual = (manualBuilds.get(showing) ?? 0) > 0;
  const compilingDocs = nextCompilingDocs(source);
  const byDoc = { ...state.diagnosticsByDoc, ...(patch.diagnosticsByDoc ?? {}) };
  // Flattened here rather than in a selector: `useStore` compares what the
  // selector returns by identity, and one that built a fresh array every
  // call would re-render for ever.
  const merged: Diagnostic[] = [];
  for (const name of patch.previews ?? state.previews) {
    // Tagged with the document it came from. The drawer merges every
    // previewed document's diagnostics into one flat list and had no way
    // to say which was which, so a project previewing three documents
    // showed three documents' errors with nothing to separate them.
    for (const item of byDoc[name] ?? []) merged.push({ ...item, document: name });
  }
  set({
    ...patch,
    compiling: current.compiling || manual,
    manualCompiling: manual,
    compilingDocs,
    stale: current.stale,
    compile: current.result,
    pdfStamp: current.pdfStamp,
    diagnostics: merged,
  });
}

/** Whether the visible document has an explicit manual build in flight. */
export const isManualCompiling = (s: Pick<State, "manualCompiling">): boolean =>
  Boolean(s.manualCompiling);

/** Whether `path` is currently compiling (from SSE or an in-flight manual trigger). */
export const isDocumentCompiling = (
  s: Pick<State, "builds" | "compilingDocs">,
  path: string,
): boolean => Boolean(s.compilingDocs?.[path] || s.builds[path]?.compiling);

/** Mark an explicit manual build (Rebuild / Ctrl-S) as in flight immediately. */
export function beginManualBuild(document: string) {
  const key = document || state.activePreview;
  manualBuilds.set(key, (manualBuilds.get(key) ?? 0) + 1);
  syncVisible();
}

/** Clear one in-flight manual build request when its HTTP call settles. */
export function endManualBuild(document: string) {
  const key = document || state.activePreview;
  const left = (manualBuilds.get(key) ?? 0) - 1;
  if (left > 0) manualBuilds.set(key, left);
  else manualBuilds.delete(key);
  syncVisible();
}

/** The preview is behind the source.  Called from the editor on every
 *  document change as well as from the event stream, because the writer
 *  sees their own keystroke long before the server hears about it.
 *
 *  Routed by path.  Without that, editing the supplementary information
 *  would mark the main document stale, no build of main would ever be
 *  scheduled, and nothing would arrive to clear it -- a preview stuck
 *  behind for the rest of the session. When the path is unknown, mark
 *  nothing and let the server's `compile_scheduled` say so a moment later:
 *  late is better than stuck. */
export function markStale(path?: string) {
  const targets = path ? state.owners[path] : undefined;
  const names = targets && targets.length ? targets : [];
  if (!names.length) return;
  const next: Record<string, DocBuild> = { ...state.builds };
  let changed = false;
  for (const name of names) {
    const current = next[name] ?? NO_BUILD;
    if (current.stale) continue;
    next[name] = { ...current, stale: true };
    changed = true;
  }
  if (changed) syncVisible({ builds: next });
}

function setStale(documents: string[] = state.previews) {
  if (!documents.length) return;
  const next: Record<string, DocBuild> = { ...state.builds };
  for (const name of documents) {
    next[name] = { ...(next[name] ?? NO_BUILD), stale: true };
  }
  syncVisible({ builds: next });
}

export type EventHandlers = {
  onReveal?: (path: string, line: number) => void;
  onShowPage?: (document: string, page: number) => void;
  onFilesChanged?: (paths: string[], structural?: boolean) => void;
  /** Paths a deletion took, from the delete route or from a peer's or an
   *  outside deletion the watcher saw.  The tabs at or under them close. */
  onFilesGone?: (paths: string[]) => void;
  onCompileDone?: (result: CompileResult) => void;
  /** A build has started. Read rather than acted on: the shell uses it to
   *  decide, *before* the build's duration is known, whether this build was
   *  caused by the writer's own typing. `settling` is the full pass the
   *  server runs after a fast one whose page flow had not settled. */
  onCompileStart?: (document: string, settling: boolean, held: number) => void;
  onStreamOpen?: () => void;
  onPreviewsChanged?: (previews: string[]) => void;
  /** `text` is the file as the agent left it and `column` where on
   *  `line` it changed, so the flash after the build can be placed on a
   *  file no editor tab holds. */
  onAgentEdit?: (path: string, line: number, text: string, column: number) => void | Promise<void>;
  onAgentFocus?: (path: string, line: number) => void;
  onRenamed?: (from: string, to: string) => void;
  /** Open a project file in a tab, as the tree does: a citation's paper. */
  onOpenFile?: (path: string) => void;
  /** The project's folder is gone from the server's disk. */
  onRootLost?: () => void;
};
export const handlers: EventHandlers = {};

export const PDF_SPLIT_CHANGED = "nexttex:pdf-split-changed";

export function connect(projectId: string) {
  source?.close();
  const connection = source = new EventSource(`/api/projects/${projectId}/events`);
  startReconcile();
  // Fires on the first connection and on every automatic reconnection, so
  // a turn that ended while the stream was down is noticed at the moment
  // the stream comes back rather than at the next timer tick.
  source.onopen = () => {
    if (source !== connection) return;
    window.dispatchEvent(new CustomEvent(PDF_SPLIT_CHANGED, { detail: { projectId } }));
    // The compile state arrives on its own, as the stream's first frame,
    // so this no longer has to carry it. The agent's does not: `reconcile`
    // asks a route.
    if (state.thinking) void reconcile();
    // A reconnection is what a server restart looks like from here.
    handlers.onStreamOpen?.();
  };
  source.onmessage = (event) => {
    if (source !== connection) return;
    let payload: any;
    try {
      payload = JSON.parse(event.data);
    } catch {
      return;
    }
    // Each event from the server starts its own count. A browser can hand
    // a backlog of them to one task: on 24 November 2026 a laptop coming
    // back from standby delivered an agent turn's worth at once, and the
    // `activity` they set in turn was reported as a burst. A loop inside
    // the handling of one event is still counted whole.
    endBurst();
    const began = performance.now();
    receive(payload);
    noteHandled(payload?.type, began, performance.now() - began);
  };
}

export function disconnect() {
  source?.close();
  source = null;
  stopReconcile();
  if (manualBuilds.size > 0) {
    manualBuilds.clear();
    syncVisible();
  }
}

// ---------------------------------------------------------------------------
// Telling the browser it is wrong
//
// Everything the chat panel does after a question is keyed on `done`
// arriving.  The server now guarantees one, but a browser that missed it --
// the tab was asleep, the stream dropped, NextTex restarted underneath a
// running turn -- would sit on `thinking` for ever with no way to find out.
// So it asks.  Not on a timer alone: the moments that matter are when the
// tab comes back and when the stream reconnects, because those are exactly
// when an event could have been missed.

let reconcileTimer: number | undefined;
let reconcileWatching = false;

export async function reconcile() {
  const id = state.projectId;
  if (!id) return;
  let report: Awaited<ReturnType<typeof api.usage>>;
  try {
    report = await api.usage(id);
  } catch {
    return; // the server is unreachable; saying so is the stream's job
  }
  if (state.projectId !== id) return; // they moved on while we asked

  // A card outlives the page that showed it.  `replayTranscript` marks an
  // unanswered card as denied, on the reasoning that the turn waiting for it
  // is gone -- which is right after a crash and wrong after a reload, where
  // the turn is still there and still waiting.  So the ones the server says
  // are open come back, answerable, matched by the id the transcript already
  // carries so a revived card replaces its own record rather than sitting
  // beside it.
  const open = report.pending ?? [];
  const settle = afterReconcile(report, state.thinking);
  if (settle === "cards") {
    const known = new Set(state.chat.map((item) => item.id));
    const chat = state.chat.map((item) =>
      item.kind === "permission" && open.some((card) => card.id === item.id)
        ? { ...item, decision: undefined }
        : item,
    );
    for (const card of open) {
      if (known.has(card.id)) continue;
      chat.push({
        kind: "permission",
        id: card.id,
        tool: card.tool,
        toolId: card.toolId ?? "",
        rule: card.rule ?? "",
        headline: card.headline ?? `Use ${card.tool}`,
        detail: card.detail ?? "",
        consequence: card.consequence ?? "",
        reason: card.reason ?? "",
        at: Date.now(),
      });
    }
    set({ chat, awaitingPermission: true, thinking: true });
    return;
  }

  if (settle === "raise") {
    // A turn is running and this browser does not know. That is exactly
    // what a reload mid-turn produces: the panel comes back from the
    // transcript, which has no idea a turn is in flight, so the Stop
    // button was absent, the composer was enabled, and the writer's next
    // question queued behind an answer they could not see arriving.
    // Every other branch here was written and this one was a bare return.
    set({ thinking: true, activity: null });
    return;
  }
  if (settle !== "lower") return;
  endText();
  pushChat({
    kind: "notice",
    id: nextId(),
    text: pick(
      "该回复已中断，TexBang 未收到结束状态。",
      "That answer was interrupted, and TexBang did not hear how it ended.",
    ),
    tone: "error",
  });
  set({ thinking: false, awaitingPermission: false, activity: null });
}

function onWake() {
  if (document.visibilityState === "visible") void reconcile();
}

function startReconcile() {
  if (reconcileWatching) return;
  reconcileWatching = true;
  document.addEventListener("visibilitychange", onWake);
  reconcileTimer = window.setInterval(() => {
    if (state.thinking) void reconcile();
  }, 60_000);
}

function stopReconcile() {
  if (!reconcileWatching) return;
  reconcileWatching = false;
  document.removeEventListener("visibilitychange", onWake);
  window.clearInterval(reconcileTimer);
}

/** The event reducer, exposed for tests.  Driving it directly is the only
 *  way to check the multi-document merge without a server and an SSE
 *  connection in the middle of it. */
export function __receive(event: any) {
  receive(event);
}

function receive(event: any) {
  if (
    event.scope === "agent" &&
    event.conversationId &&
    state.activeConversationId &&
    event.conversationId !== state.activeConversationId
  ) {
    return;
  }
  switch (event.type) {
    case "library_scan":
      set({ library: event as any });
      break;
    case "paper_pdfs_changed":
      if ((event.version ?? 0) < state.paperPdfsVersion) break;
      set({ paperPdfs: event.links ?? {}, paperPdfsVersion: event.version ?? 0 });
      break;
    case "previews_changed": {
      // A renamed document moves the tabs and the strip in one write.  The
      // rename route publishes this before its own `renamed` event, so by
      // the time that arrives nothing here matches the old path, which the
      // route already says is safe.  The editor's buffers are told through
      // the same handler the `renamed` event uses.
      const renamed: Record<string, string> = event.renamed ?? {};
      const moved = renamePaths(state, renamed);
      const strip: string[] = event.previews ?? moved.previews;
      syncVisible({
        ...(moved.touched
          ? {
              tabs: moved.tabs,
              activePath: moved.activePath,
              viewing: moved.viewing as State["viewing"],
              builds: moved.builds,
              diagnosticsByDoc: moved.diagnosticsByDoc,
            }
          : {}),
        previews: strip,
        candidates: event.candidates ?? [],
        owners: event.owners ?? {},
        activePreview: strip.includes(moved.activePreview)
          ? moved.activePreview
          : event.visible ?? moved.activePreview,
      });
      for (const [from, to] of Object.entries(renamed)) handlers.onRenamed?.(from, to);
      // A move the strip could not follow, a new name that would build to
      // the same PDF as another document, is said rather than swallowed.
      if (event.notice) set({ error: String(event.notice) });
      handlers.onPreviewsChanged?.(strip);
      break;
    }
    case "compile_scheduled": {
      // A build is coming but has not started, so those previews are
      // already behind what is on screen.  With autocompile off no build is
      // coming at all and this is where the document rests.
      const named: string[] = event.documents ?? [];
      const next = { ...state.builds };
      for (const name of named.length ? named : state.previews) {
        next[name] = { ...(next[name] ?? NO_BUILD), stale: true };
      }
      syncVisible({ builds: next });
      break;
    }
    case "project_access":
    case "members_changed": {
      const access = typeof event.canEdit === "boolean"
        ? { canEdit: event.canEdit, projectRole: event.myRole as ProjectRole }
        : {};
      set({
        ...access,
        ...(event.type === "members_changed" ? { membersVersion: state.membersVersion + 1 } : {}),
        ...(event.rejected ? { error: pick("你已无编辑权限，刚才的修改未保存。", "Read-only access. Your last edit was not saved.") } : {}),
      });
      break;
    }
    case "agent_presence": {
      const agents = Array.isArray(event.agents) ? (event.agents as ActiveAgentPresence[]) : [];
      set({ activeAgents: agents });
      break;
    }
    case "agent_conversations_changed": {
      set({ conversationsVersion: state.conversationsVersion + 1 });
      break;
    }
    case "collab_peers": {
      // A peer arriving or going away, as a transition rather than as the
      // next four-second poll. The tab strip drew nothing for "nobody is
      // here", nothing for "somebody is here and is not rendered", and
      // nothing for "they have gone for good": three situations, one empty
      // space. This is what tells it which.
      set({
        share: {
          shared: Boolean(event.shared),
          me: String(event.me ?? ""),
          members: (event.members ?? []) as Member[],
          removed: Boolean(event.removed),
        },
        shareVersion: state.shareVersion + 1,
      });
      break;
    }
    case "compile_state": {
      // The stream's first frame, on every connection and every automatic
      // reconnection. `compile_start` and `compile_done` are news, sent to
      // whoever is listening at that instant and never kept, so a tab that
      // opened a project and built in the same breath missed its own build
      // starting, and a stream that dropped mid-build came back with
      // `compiling` raised and nothing left to lower it. This is the state
      // rather than the news: it is how the flag gets a way back.
      const next = { ...state.builds };
      for (const row of event.documents ?? []) {
        const name = row.document as string;
        const current = next[name] ?? NO_BUILD;
        if (row.build != null) builds.set(name, row.build);
        next[name] = {
          ...current,
          compiling: Boolean(row.compiling),
          // Only ever raised here. A snapshot is authoritative about what
          // is running; what a build *produced* arrives with its own
          // `compile_done`, and a browser that has one must not lose it.
          result: current.result,
        };
      }
      syncVisible({ builds: next });
      break;
    }
    case "compile_start": {
      // Cleared here rather than when the build finishes: a keystroke made
      // *during* a build leaves the preview behind again the moment the
      // build lands, and clearing at the end would wipe that.
      const name = event.document ?? state.activePreview;
      if (event.build != null) builds.set(name, event.build);
      syncVisible({
        builds: {
          ...state.builds,
          [name]: { ...(state.builds[name] ?? NO_BUILD), compiling: true, stale: false },
        },
      });
      handlers.onCompileStart?.(name, Boolean(event.settling), Number(event.held) || 0);
      break;
    }
    case "compile_done": {
      const name = event.document ?? state.activePreview;
      const current = state.builds[name] ?? NO_BUILD;
      if (event.outcome === "cancelled") {
        // A superseded build says nothing about the document; leave the
        // diagnostics and the PDF exactly as they were.  Its result also
        // arrives *after* its replacement has started, so clearing
        // `compiling` here would clear it for a build still running --
        // which under the status dot is a dot that breathes for ever.
        // Only the build nothing has superseded may end the compiling
        // state.
        if (event.build != null && event.build === builds.get(name)) {
          syncVisible({
            builds: { ...state.builds, [name]: { ...current, compiling: false } },
          });
        }
        break;
      }
      syncVisible({
        builds: {
          ...state.builds,
          [name]: {
            ...current,
            compiling: false,
            // Deliberately not `stale: false` here.  Staleness is cleared
            // when a build *starts*, because a keystroke made while one was
            // running leaves the preview behind again the moment that build
            // lands -- and clearing it here would wipe exactly that
            // keystroke.
            result: event as CompileResult,
            pdfStamp: Date.now(),
          },
        },
        // Replaced for this document only.  One shared list meant each
        // build wiped the other document's errors.
        diagnosticsByDoc: {
          ...state.diagnosticsByDoc,
          [name]: event.diagnostics ?? [],
        },
      });
      handlers.onCompileDone?.(event as CompileResult);
      break;
    }
    case "files_changed":
      // An empty list means no document reads the file. For older servers
      // use the last known owners until compile_scheduled arrives.
      setStale(event.affectedDocuments ?? (event.paths?.length
        ? event.paths.flatMap((path: string) => state.owners[path] ?? [])
        : state.previews));
      // Our own save, coming back around.  The buffer already holds it, and
      // reloading would fight a caret that has moved on since.
      if (event.origin && event.origin === clientId) break;
      // The agent rewrote the script whose failed run is on screen: the
      // pane offers a rerun rather than running it, since the agent's own
      // runs pass the permission fence and a rerun from here would not.
      if (agentChangedScript(state.script, event.paths ?? [], Boolean(event.byAgent))) {
        set({ script: { ...state.script!, changedByAgent: true } });
      }
      handlers.onFilesChanged?.(event.paths ?? [], event.structural !== false);
      if (Array.isArray(event.gone) && event.gone.length) {
        handlers.onFilesGone?.(event.gone.map(String));
      }
      break;
    case "history_changed":
      // A file's log gained a version: ours, a collaborator's absorbed
      // through sync, or the trash's.  The panel reads it if it is open.
      set({
        historyChanged: {
          paths: Array.isArray(event.paths) ? event.paths.map(String) : [],
          at: Date.now(),
        },
      });
      break;
    case "conversation_reset":
      // Another tab started a new conversation.  This one is holding a
      // transcript the server has filed away and will not answer for.
      clearChat();
      break;
    case "conversation_continued":
      // A past conversation became the live one, from this tab or
      // another: every tab draws it from the server's record, which
      // already ends with the line saying how it was continued.
      void reloadConversation();
      break;
    case "agent_settings":
      // `mode` where a current server sends one, and the old boolean where
      // it does not, so a browser talking to an install that has not been
      // updated still shows something true.
      set({
        mode:
          event.mode === "project" || event.mode === "all" || event.mode === "ask"
            ? event.mode
            : event.auto
              ? "project"
              : "ask",
      });
      break;
    case "script_start": {
      // A run of the script this window is looking at, from here, from
      // another window or from the agent: the tab breathes and the pane
      // says so.  A run of any other script is not this window's news.
      const held = state.script;
      if (!held || held.path !== event.script) break;
      set({
        script: { ...held, running: true, live: { run: event.run, out: "", err: "" } },
        previewShowing: "script",
      });
      break;
    }
    // What the run has printed so far, a frame at a time.  Only for the
    // run in flight: a superseded run's tail can arrive after the new
    // run's start frame, and belongs to nothing on screen.
    case "script_output": {
      const held = state.script;
      if (!held || held.path !== event.script || !held.live || held.live.run !== event.run) break;
      const live = event.stream === "err"
        ? { ...held.live, err: held.live.err + event.text }
        : { ...held.live, out: held.live.out + event.text };
      set({ script: { ...held, live } });
      break;
    }
    // Which scripts are running, first thing on every connection. A run
    // that ended while the stream was away left the tab saying Running
    // (Q-034); one that started while it was away showed nothing. Either
    // way the last run is asked for, as a tab coming to the front does.
    case "script_state": {
      const held = state.script;
      if (!held) break;
      const now = (event.running as string[]).includes(held.path);
      if (now === held.running) break;
      const id = state.projectId;
      set({ script: { ...held, running: now, live: now ? held.live : null } });
      if (!id) break;
      api.lastScriptRun(id, held.path).then(
        (last) => {
          if (get().projectId !== id) return;
          const current = get().script;
          if (current?.path !== held.path) return;
          set({ script: {
            ...current,
            running: last.running,
            result: resultFrom(last, current.result),
            live: last.running ? (last.live ?? null) : null,
          } });
        },
        () => undefined,
      );
      break;
    }
    case "script_done": {
      const held = state.script;
      if (!held || held.path !== event.script) break;
      const { type: _type, ...result } = event;
      set({
        script: {
          ...held,
          running: false,
          result: result as ScriptResult,
          live: null,
          changedByAgent: false,
        },
      });
      break;
    }
    case "renamed":
      // A move in another tab.  The tree refresh that follows would show the
      // file in its new place while this tab's open tab still pointed at the
      // old one, and the next autosave would write it back there.
      handlers.onRenamed?.(event.from, event.to);
      break;
    case "reveal":
      handlers.onReveal?.(event.path, event.line);
      break;
    // The agent's half of a double-click on the page: the preview pane
    // turns to a page of a document on the strip.  Store state for the
    // strip, since the tab has to come to the front, and a handler for
    // the page, which is the pane's to scroll to.
    case "show_page":
      setActivePreview(event.document, { previewShowing: "document" });
      handlers.onShowPage?.(event.document, event.page);
      break;
    // Where the agent is *about* to write, emitted the moment the fence
    // approves the call rather than after the edit has landed. The editor
    // already followed an edit once it existed; this is the half that makes
    // it feel like watching somebody work rather than reading a report.
    case "focus":
      handlers.onAgentFocus?.(event.path, event.line);
      break;
    case "context_changed":
      if (state.projectId) refreshContext(state.projectId);
      break;
    case "trash_changed":
      if (state.projectId) refreshTrash(state.projectId);
      break;
    case "comments_changed":
      if (state.projectId) refreshComments(state.projectId);
      break;
    case "root_lost":
      // The server has closed the project: its folder was deleted, moved,
      // or is on a drive that went away.  Nothing typed from here on
      // would reach a disk, so the editor is left rather than kept open
      // over nothing, and the list says what happened.
      set({ lostFolder: { name: String(event.name ?? ""), shared: Boolean(event.shared) } });
      handlers.onRootLost?.();
      break;
    case "pdf_split_changed":
      if (typeof event.document === "string") {
        window.dispatchEvent(new CustomEvent(PDF_SPLIT_CHANGED, {
          detail: { projectId: state.projectId, document: event.document },
        }));
      }
      break;
    case "project_changed":
      // A rename, from this window, another one or the projects screen,
      // rides on the same event, so the name at the top and the page's
      // title follow it.
      if (typeof event.name === "string" && event.name) set({ projectName: event.name });
      // A settings change invalidates the preview, and the three switches
      // ride on the same event so that nothing has to re-read the whole
      // project to learn one boolean. A word limit changes nothing the
      // build makes, so a change to the limits alone leaves the page as
      // it is rather than marking it out of date.
      if (typeof event.autocompile === "boolean") {
        const settings = {
          autocompile: event.autocompile,
          markErrors: event.markErrors,
          markWarnings: event.markWarnings,
          engine: engineOf(event.engine),
          shellEscape: shellEscapeOf(event.shellEscape),
          pageLimit: countOf(event.pageLimit),
          blind: event.blind === true,
          pdfa: event.pdfa === true,
          language: typeof event.language === "string" ? event.language : "",
          wordLimits: limitsOf(event.wordLimits),
          keepAllVersions: event.keepAllVersions === true,
          notShared: Array.isArray(event.notShared)
            ? event.notShared.filter((item: unknown) => typeof item === "string")
            : [],
          notSharedDefaults: event.notSharedDefaults !== false,
          hiddenWarnings: hiddenOf(event.hiddenWarnings),
        };
        const was = state.settings as Record<string, unknown>;
        const moved = (Object.keys(settings) as (keyof typeof settings)[]).some(
          (key) =>
            key !== "wordLimits" && key !== "keepAllVersions" && key !== "notShared"
            && key !== "notSharedDefaults" && key !== "hiddenWarnings" && was[key] !== settings[key],
        );
        if (moved) setStale();
        set({ settings });
      } else {
        setStale();
      }
      break;
    case "turn_start": {
      // A new turn has no plan and no activity yet.  The plan is the
      // turn's own, so it does not survive into the next one.
      const without = state.chat.filter((item) => item.kind !== "plan");
      // A turn the agent began on its own is drawn as where it came from,
      // and never takes the place of a question this tab is still sending.
      const origin = event.origin && typeof event.origin === "object" ? event.origin : null;
      if (origin) {
        set({
          thinking: true, activity: null, turnEdits: [],
          chat: [...without, {
            kind: "injected" as const, id: nextId(),
            label: String(origin.label ?? ""), name: String(origin.name ?? ""),
            text: String(origin.text ?? ""), at: Date.now(),
          }],
        });
        break;
      }
      const asked = [...without].reverse().find((item) => item.kind === "user");
      const askedBy = typeof event.askedBy === "string" && event.askedBy ? event.askedBy : undefined;
      const chat =
        asked && (asked as { pending?: boolean }).pending
          ? without.map((item) =>
              item === asked
                ? { ...item, pending: false, text: event.prompt ?? item.text, ...(askedBy ? { askedBy } : {}) }
                : item,
            )
          : [
              ...without,
              {
                kind: "user" as const, id: nextId(),
                text: String(event.prompt ?? ""), at: Date.now(),
                ...(askedBy ? { askedBy } : {}),
              },
            ];
      set({ thinking: true, activity: null, chat, turnEdits: [] });
      break;
    }
    case "turn_origin": {
      // Where a turn the agent began on its own came from, which the CLI
      // says only at its end: the line drawn at its start takes it.
      const origin = event.origin && typeof event.origin === "object" ? event.origin : null;
      const last = [...state.chat].reverse().find((item) => item.kind === "injected");
      if (origin && last) {
        updateChat(last.id, {
          label: String(origin.label ?? ""), name: String(origin.name ?? ""),
          text: String(origin.text ?? ""),
        } as Partial<ChatItem>);
      }
      break;
    }
    case "text":
      if (!state.activity || state.activity.kind !== "writing") {
        set({
          activity: {
            kind: "writing", id: "", name: "", label: "Writing",
            since: Date.now(),
          },
        });
      }
      appendText(event.text ?? "");
      break;
    case "text_end":
      endText();
      if (state.activity?.kind === "writing") set({ activity: null });
      break;
    // The model's own plan for the turn.  Handled here rather than being
    // pushed as a tool row, and replaced in place rather than appended, so
    // a turn that revises its list four times shows one list and not four.
    case "tool_use":
      endText();
      if (event.name === "TodoWrite") {
        setPlan(event.input);
        break;
      }
      pushChat({
        kind: "tool",
        id: event.id ?? nextId(),
        name: event.name,
        summary: summariseTool(event.name, event.input),
      });
      set({
        activity: {
          kind: "tool",
          id: event.id ?? "",
          name: event.name ?? "",
          label: summariseTool(event.name, event.input),
          since: Date.now(),
        },
      });
      break;
    case "tool_done": {
      // Matched on the id, and on the name when the id does not line up.
      // The id here is the CLI's and the row's is the assistant message's;
      // they are believed to be the same and a mismatch must cost a
      // duration rather than an activity line that never clears.
      if (event.id && event.ms != null) {
        const target = state.chat.find(
          (item) => item.kind === "tool" && item.id === event.id,
        );
        if (target) {
          updateChat(event.id, { ms: event.ms, ok: event.ok !== false } as any);
        }
      }
      const running = state.activity;
      if (
        running &&
        running.kind === "tool" &&
        (running.id === event.id || running.name === event.name)
      ) {
        set({ activity: null });
      }
      break;
    }
    // The fact of it, never the text.  The panel is 380px wide beside a
    // manuscript, and a column of reasoning would bury the answer and the
    // edits under something nobody reads twice.
    case "thinking":
      set({
        activity: {
          kind: "thinking", id: "", name: "", label: "Thinking",
          since: Date.now(),
        },
      });
      break;
    case "thinking_end":
      if (state.activity?.kind === "thinking") set({ activity: null });
      break;
    case "permission": {
      endText();
      // A card that arrives already answered -- a rule the writer set
      // earlier, or automatic approval -- is a record, not a question.
      // Marking the composer as waiting for an answer to it would disable
      // it until a card nobody will ever see is resolved.
      const decided = event.decision ?? "";
      if (!decided) set({ awaitingPermission: true });
      pushChat({
        kind: "permission",
        id: event.id,
        tool: event.tool,
        toolId: event.toolId ?? "",
        rule: event.rule ?? "",
        headline: event.headline ?? `Use ${event.tool}`,
        detail: event.detail ?? "",
        consequence: event.consequence ?? "",
        reason: event.reason ?? "",
        decision: decided || undefined,
        at: Date.now(),
      });
      break;
    }
    case "edit": {
      const { added, removed } = countDiff(event.before ?? "", event.after ?? "");
      pushChat({
        kind: "edit",
        // The server assigns this so an undo can be recorded against it.
        id: event.id || nextId(),
        path: event.path,
        before: event.before ?? "",
        after: event.after ?? "",
        added,
        removed,
        state: "live",
      });
      if (!state.turnEdits.includes(event.path)) {
        set({ turnEdits: [...state.turnEdits, event.path] });
      }
      {
        const line = firstChangedLine(event.before ?? "", event.after ?? "");
        handlers.onAgentEdit?.(
          event.path, line, event.after ?? "",
          firstChangedColumn(event.before ?? "", event.after ?? "", line),
        );
      }
      break;
    }
    case "error":
      endText();
      pushChat({
        kind: "notice",
        id: nextId(),
        text: event.message ?? "Something went wrong.",
        tone: "error",
      });
      break;
    // News rather than a failure, and it reached nothing at all before
    // this.  The agent emits one when a permission card has gone ten
    // minutes without an answer and it has said no on the writer's behalf,
    // which is precisely the moment they need telling: the card is gone,
    // the turn moved on, and nothing said why.
    // A file event the writer has to hear about but that is nobody's turn:
    // two people's new files of one name kept as two (Q-009). The notices
    // region, where a replace or an upload says what it did.
    case "file_notice":
      set({ error: event.message ?? "" });
      break;
    case "notice":
      endText();
      pushChat({
        kind: "notice",
        id: nextId(),
        text: event.message ?? "",
        tone: event.tone === "continued" ? "continued" : "plain",
      });
      break;
    case "compacted":
      endText();
      pushChat({
        kind: "compacted", id: nextId(),
        before: typeof event.beforePercent === "number" ? event.beforePercent : null,
        after: null, at: Date.now(),
      });
      break;
    case "page":
      endText();
      pushChat({ kind: "page", id: nextId(), name: String(event.name ?? "") });
      break;
    case "refused":
      endText();
      pushChat({
        kind: "refused", id: nextId(), tool: String(event.tool ?? ""),
        headline: String(event.headline ?? ""), detail: String(event.detail ?? ""),
        at: Date.now(),
      });
      break;
    case "limits":
      if (state.session?.available) {
        set({ session: { ...state.session, limits: Array.isArray(event.limits) ? event.limits : [] } });
      }
      break;
    case "remote":
      if (state.session?.available) {
        set({
          session: {
            ...state.session,
            remote: {
              enabled: state.session.remote?.enabled ?? false,
              state: String(event.state ?? "off"),
              url: String(event.url ?? state.session.remote?.url ?? ""),
            },
          },
        });
      }
      break;
    case "done": {
      endText();
      // How full the conversation is after this turn, and the line a
      // compaction in it left takes the number it went down to.
      if (event.context && typeof event.context === "object") {
        const after = typeof event.context.percentage === "number" ? event.context.percentage : null;
        const open = [...get().chat].reverse().find(
          (item) => item.kind === "compacted" && item.after === null,
        );
        if (open && after !== null) updateChat(open.id, { after } as Partial<ChatItem>);
        const current = get().session;
        if (current?.available) set({ session: { ...current, context: event.context } });
      }
      // Including `awaitingPermission`: interrupting a turn with a card open
      // cancels the pending answer server-side, so the card is gone but
      // nothing was ever going to clear the flag -- and the composer stayed
      // disabled saying it was waiting on an approval that no longer exists.
      set({ thinking: false, awaitingPermission: false, activity: null });
      break;
    }
  }
}

/** The model's plan for this turn, from a `TodoWrite` call's arguments.
 *
 *  The shape is the CLI's: a list of items each with a content string and a
 *  status.  Anything unrecognised is dropped rather than rendered as a
 *  blank row, because a plan with an empty line in it reads as a bug in the
 *  panel rather than as a model that phrased something oddly. */
function setPlan(input: any): void {
  const raw = Array.isArray(input?.todos) ? input.todos : [];
  const items = raw
    .map((entry: any) => ({
      text: String(entry?.content ?? entry?.activeForm ?? "").trim(),
      state:
        entry?.status === "completed"
          ? ("done" as const)
          : entry?.status === "in_progress"
            ? ("active" as const)
            : ("pending" as const),
    }))
    .filter((entry: { text: string }) => entry.text);
  if (!items.length) return;
  // Moved to the end rather than revised in place, which is the one thing
  // looking at it changed. In place, the plan stayed where it first
  // appeared, so a turn with any output at all scrolled it away and the
  // panel was carrying a list of what it intended to do somewhere the
  // reader could not see, which is the opposite of the point.
  //
  // A revised plan is new information, and new information goes where all
  // the other new information goes: at the bottom, which is also where the
  // pin-to-bottom effect is already looking. The id is kept, so React
  // reuses the row rather than replacing it.
  const existing = state.chat.find((item) => item.kind === "plan");
  const id = existing ? existing.id : nextId();
  const rest = existing
    ? state.chat.filter((item) => item.kind !== "plan")
    : state.chat;
  state.chat = [...rest, { kind: "plan", id, items }];
  commit();
}

export function summariseTool(name: string, input: any): string {
  if (!input) return name;
  if (name === "Bash") return String(input.command ?? "");
  // The note is the whole point of this one; a path lookup finds nothing
  // and the row would read as a verb with no object.
  if (name === "mcp__nexttex__remember") return String(input.note ?? "");
  if (name === "mcp__nexttex__revise_memory") return String(input.new || `Removed: ${input.old ?? ""}`);
  // What a comment tool was done to: the file whose threads were read, and
  // the words the answered thread was left on, found in the threads the
  // drawer already holds, since the call names the thread only by its id.
  const bare = name.replace(/^mcp__nexttex__/, "");
  if (bare === "list_comments") return input.path ? `on ${input.path}` : "";
  // A page is named by its address; it has no path.
  if (bare === "publish_page" || bare === "read_page" || bare === "edit_page") return String(input.name ?? "");
  if (bare === "reply_to_comment") {
    const thread = state.comments.find((one) => one.id === input.thread);
    return thread?.quote ? `on ${thread.quote}` : "";
  }
  const path = String(input.file_path ?? input.path ?? input.pattern ?? "");
  // The verb for this one is "Rewrote lines", so the object has to be the
  // lines. Without them the row read `Rewrote lines  chapters/one.tex`,
  // which names a file and not the part of it that changed.
  if (name === "mcp__nexttex__replace_range" && input.from_line) {
    return `${path} ${input.from_line} to ${input.to_line ?? input.from_line}`;
  }
  return path;
}

/** Empty the conversation panel.
 *
 *  Not `usage`, which is what this project has cost rather than what was
 *  said, and not the composer draft, which is the writer's own typing. */
/** The live conversation again, from the server, and the session's name
 *  with it, since a continued conversation brings its own. */
export async function reloadConversation(): Promise<void> {
  const projectId = state.projectId;
  const requestedConvId = state.activeConversationId;
  if (!projectId) return;
  try {
    const answer = await api.agentTranscript(projectId, requestedConvId);
    if (state.projectId !== projectId) return;
    if (requestedConvId !== null && state.activeConversationId !== requestedConvId) return;
    if (answer.conversationId && !state.activeConversationId) {
      set({ activeConversationId: answer.conversationId });
    }
    replayTranscript(answer.items, { running: answer.busy });
  } catch {
    // The next event or a reload draws it; nothing here to say.
  }
  try {
    const session = await api.agentSession(projectId);
    if (state.projectId === projectId) set({ session });
  } catch {
    /* the Session view asks again when it opens */
  }
}

export function clearChat(): void {
  if (streamTimer !== null) {
    window.clearTimeout(streamTimer);
    streamTimer = null;
  }
  streamingId = null;
  streamBuffer = "";
  set({ chat: [], thinking: false, awaitingPermission: false, activity: null });
}

export function resolvePermission(
  id: string,
  decision: "allow" | "always" | "conversation" | "deny",
) {
  updateChat(id, { decision } as any);
  const outstanding = state.chat.some(
    (item) => item.kind === "permission" && !item.decision && item.id !== id,
  );
  set({ awaitingPermission: outstanding });
}

export function markReverted(id: string) {
  updateChat(id, { state: "reverted" } as any);
}

export function markLive(id: string) {
  updateChat(id, { state: "live" } as any);
}

// "I could not ask" was being stored as "there is nothing". Each of these
// three catches set an empty list, so a panel whose request failed drew
// its ordinary empty state: no versions of this file yet, an empty trash,
// no repository. All three are things a writer acts on, and the last one
// puts the GitHub card in front of somebody who already has a remote.
//
// A third state, and it is the panel's job to draw it.
export async function refreshHistory(projectId: string, path: string) {
  try {
    const res = await api.history(projectId, path);
    if (get().projectId !== projectId || get().activePath !== path) return;
    set({ history: res.versions, historyFailed: false });
  } catch {
    if (get().projectId !== projectId || get().activePath !== path) return;
    set({ history: [], historyFailed: true });
  }
}

export async function refreshTrash(projectId: string) {
  try {
    const res = await api.trash(projectId);
    if (get().projectId !== projectId) return;
    set({ trash: res.entries, trashFailed: false });
  } catch {
    if (get().projectId !== projectId) return;
    set({ trash: [], trashFailed: true });
  }
}

export async function refreshPaperPdfs(projectId: string) {
  try {
    const { links, version } = await api.paperPdfs(projectId);
    if (get().projectId !== projectId || version < get().paperPdfsVersion) return;
    set({ paperPdfs: links, paperPdfsVersion: version });
  } catch {
    /* the next change brings them */
  }
}

export async function refreshComments(projectId: string) {
  try {
    const { threads } = await api.comments(projectId);
    if (get().projectId !== projectId) return;
    const open = get().openThread;
    set({
      comments: threads,
      // A thread deleted elsewhere closes its card here.
      openThread: open && threads.some((thread) => thread.id === open) ? open : null,
    });
  } catch {
    /* the next event tries again */
  }
}

export async function refreshGit(projectId: string) {
  try {
    const git = await api.git(projectId);
    if (get().projectId !== projectId) return;
    set({ git, gitFailed: false });
  } catch {
    if (get().projectId !== projectId) return;
    set({ git: null, gitFailed: true });
  }
}

export async function refreshContext(projectId: string) {
  try {
    const result = await api.context(projectId);
    if (get().projectId !== projectId) return;
    set({ contextDocs: result.documents, contextStale: result.stale });
  } catch {
    /* the panel simply stays as it was */
  }
}

export { nextId };
