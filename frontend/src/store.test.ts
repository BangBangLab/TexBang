import { describe, expect, test } from "vitest";
import {
  chatFromTranscript,
  countDiff,
  firstChangedColumn,
  firstChangedLine,
  get,
  markStale,
  replayTranscript,
  set,
  summariseTool,
  __receive,
} from "./store";

/** Reading a diff, which the chat panel does for every edit Claude makes.
 *
 *  Both of these are silent when wrong: a caret that lands on the wrong
 *  line, or a chip that says +3/−3 for a paragraph that moved.
 */

// These exact cases are asserted against the two Python copies of this
// function in `tests/test_agent_parity.py`, because one answer with three
// implementations drifts apart silently and nothing in either language
// would notice.
// The flash after an agent's build is placed on its line by this column,
// which is all there is to go on when no editor tab holds the file.
describe("where on its line an edit begins", () => {
  test("the first column the line differs at", () => {
    const before = "\\section{One}\nThe decay is fast in hexane.\n";
    const after = "\\section{One}\nThe decay is fast in cyclohexane.\n";
    expect(firstChangedColumn(before, after, 2)).toBe("The decay is fast in ".length);
  });

  test("a new line, or one left as it was, starts at its beginning", () => {
    expect(firstChangedColumn("a", "a\nb", 2)).toBe(0);
    expect(firstChangedColumn("a\nb", "a\nb", 2)).toBe(0);
  });

  test("text added at a line's end is found at the end", () => {
    expect(firstChangedColumn("abc", "abc def", 1)).toBe(3);
  });
});

describe("where an edit begins", () => {
  test("identical text has no first changed line", () => {
    expect(firstChangedLine("a\nb\nc", "a\nb\nc")).toBe(1);
  });

  test("a change on the first line is line one", () => {
    expect(firstChangedLine("a\nb", "A\nb")).toBe(1);
  });

  test("a change in the middle is found", () => {
    expect(firstChangedLine("a\nb\nc", "a\nB\nc")).toBe(2);
  });

  test("an append points at the first new line", () => {
    expect(firstChangedLine("a\nb", "a\nb\nc")).toBe(3);
  });

  test("a deletion points at where the text used to be", () => {
    expect(firstChangedLine("a\nb\nc", "a\nc")).toBe(2);
  });

  test("writing into an empty file is line one", () => {
    expect(firstChangedLine("", "the first sentence")).toBe(1);
  });
});

describe("how much changed", () => {
  test("an added line counts once", () => {
    expect(countDiff("a\nb", "a\nnew\nb")).toEqual({ added: 1, removed: 0 });
  });

  test("a removed line counts once", () => {
    expect(countDiff("a\nb\nc", "a\nc")).toEqual({ added: 0, removed: 1 });
  });

  test("a rewritten line is one of each", () => {
    expect(countDiff("a\nb", "a\nB")).toEqual({ added: 1, removed: 1 });
  });

  test("no change is nothing", () => {
    expect(countDiff("a\nb", "a\nb")).toEqual({ added: 0, removed: 0 });
  });

  test("a line that only moved is not counted twice", () => {
    // LaTeX repeats lines constantly -- \centering, \hline, blank lines --
    // and a naive line-by-line count reports a moved one as +1 and −1.
    const before = "\\begin{figure}\n\\centering\n\\caption{One}\n\\end{figure}";
    const after = "\\begin{figure}\n\\caption{One}\n\\centering\n\\end{figure}";
    const { added, removed } = countDiff(before, after);
    expect(added).toBeLessThanOrEqual(1);
    expect(removed).toBeLessThanOrEqual(1);
  });
});

// ---------------------------------------------------------------------------
// Several previewed documents
//
// The bug these stand guard over: one shared diagnostics list meant each
// build erased the other document's errors, twice per debounce.


function reset() {
  set({
    previews: ["main.tex", "esi.tex"],
    activePreview: "main.tex",
    builds: {},
    diagnosticsByDoc: {},
    owners: { "main.tex": ["main.tex"], "esi.tex": ["esi.tex"] },
  });
}

const done = (document: string, diagnostics: any[]) => ({
  type: "compile_done", document, build: 1, outcome: "ok", diagnostics,
});

describe("diagnostics from several documents", () => {
  test("keeps both documents' errors rather than replacing", () => {
    reset();
    __receive(done("main.tex", [{ severity: "error", file: "main.tex", line: 3 }]));
    __receive(done("esi.tex", [{ severity: "error", file: "esi.tex", line: 9 }]));
    expect(get().diagnostics).toHaveLength(2);
  });

  test("a clean build clears only its own document", () => {
    reset();
    __receive(done("main.tex", [{ severity: "error", file: "main.tex", line: 3 }]));
    __receive(done("esi.tex", [{ severity: "error", file: "esi.tex", line: 9 }]));
    __receive(done("main.tex", []));
    expect(get().diagnostics).toHaveLength(1);
    expect(get().diagnostics[0].file).toBe("esi.tex");
  });

  test("a cancelled build changes nothing", () => {
    reset();
    __receive(done("esi.tex", [{ severity: "error", file: "esi.tex", line: 9 }]));
    __receive({ type: "compile_done", document: "esi.tex", outcome: "cancelled", build: 99 });
    expect(get().diagnostics).toHaveLength(1);
  });
});

describe("staleness is routed to the documents that read the file", () => {
  test("unrelated changes leave a first build current, real edits during it survive", () => {
    reset();
    for (const document of ["main.tex", "esi.tex"]) {
      __receive({ type: "compile_start", document, build: 1 });
    }
    __receive({ type: "files_changed", paths: [".agents", ".claude"] });
    __receive({ type: "files_changed", paths: ["notes.md"], affectedDocuments: [] });
    __receive({ type: "files_changed", paths: ["figure.png"], affectedDocuments: ["esi.tex"] });
    __receive(done("main.tex", []));
    __receive(done("esi.tex", []));
    expect(get().builds["main.tex"].stale).toBe(false);
    expect(get().builds["esi.tex"].stale).toBe(true);
    __receive({ type: "files_changed", paths: [] });
    expect(get().builds["main.tex"].stale).toBe(true);
  });

  test("marks only the documents that read what changed", () => {
    reset();
    __receive({ type: "compile_start", document: "main.tex", build: 1 });
    __receive({ type: "compile_start", document: "esi.tex", build: 1 });
    // Editing the supplementary information must not leave the main
    // document stale for ever with no build coming to clear it.
    markStale("esi.tex");
    expect(get().builds["esi.tex"].stale).toBe(true);
    expect(get().builds["main.tex"].stale).toBe(false);
  });

  test("says nothing about a file it cannot place", () => {
    reset();
    markStale("mystery.tex");
    expect(get().builds["main.tex"]?.stale ?? false).toBe(false);
  });
});

describe("a renamed document moves the tabs and the strip in one write", () => {
  test("every field that names the path follows it", () => {
    reset();
    set({
      tabs: [{ path: "main.tex" }, { path: "notes.tex" }],
      activePath: "main.tex",
      builds: { "main.tex": { compiling: false, stale: true, result: null, pdfStamp: 7 } },
      diagnosticsByDoc: { "main.tex": [{ severity: "error", file: "main.tex", line: 1 } as any] },
    });
    __receive({
      type: "previews_changed",
      previews: ["paper.tex", "esi.tex"],
      candidates: [],
      owners: { "paper.tex": ["paper.tex"], "esi.tex": ["esi.tex"] },
      visible: "paper.tex",
      renamed: { "main.tex": "paper.tex" },
    });
    expect(get().tabs.map((tab) => tab.path)).toEqual(["paper.tex", "notes.tex"]);
    expect(get().activePath).toBe("paper.tex");
    expect(get().activePreview).toBe("paper.tex");
    // The build dot and the diagnostics survive the rename.
    expect(get().builds["paper.tex"].pdfStamp).toBe(7);
    expect(get().builds["main.tex"]).toBeUndefined();
    expect(get().diagnostics[0].file).toBe("main.tex");
    expect(get().diagnostics[0].document).toBe("paper.tex");
  });

  test("a notice about a move the strip could not follow is said", () => {
    reset();
    set({ error: null });
    __receive({
      type: "previews_changed",
      previews: ["main.tex"],
      candidates: [],
      owners: {},
      visible: "main.tex",
      renamed: {},
      notice: "main.tex already builds to main.pdf",
    });
    expect(get().error).toContain("main.pdf");
  });
});

describe("a script's run reaches the window looking at it", () => {
  const done = (script: string) => ({
    type: "script_done", script, run: 2, by: "agent", ok: false, code: 1,
    out: "", err: "boom", figures: [], saved: [],
  });

  test("a run of the script on the strip fills its tab, whoever ran it", () => {
    set({
      script: { path: "scripts/fig.py", running: false, result: null, live: null, changedByAgent: false },
      previewShowing: "document",
    });
    __receive({ type: "script_start", script: "scripts/fig.py", run: 2, by: "agent" });
    expect(get().script?.running).toBe(true);
    expect(get().previewShowing).toBe("script");
    __receive(done("scripts/fig.py"));
    expect(get().script?.running).toBe(false);
    expect(get().script?.result?.err).toBe("boom");
  });

  test("a run of any other script is not this window's news", () => {
    set({
      script: { path: "scripts/fig.py", running: false, result: null, live: null, changedByAgent: false },
    });
    __receive(done("scripts/other.py"));
    expect(get().script?.result).toBeNull();
  });

  test("output appends to the live run while it goes, and the done frame replaces it", () => {
    // A script printing progress for ninety seconds showed nothing until
    // it ended.  Frames append as they arrive; the done frame carries the
    // whole result and clears the live buffer.
    set({
      script: { path: "scripts/fig.py", running: false, result: null, live: null, changedByAgent: false },
    });
    __receive({ type: "script_start", script: "scripts/fig.py", run: 2, by: "writer" });
    __receive({ type: "script_output", script: "scripts/fig.py", run: 2, stream: "out", text: "one\n" });
    __receive({ type: "script_output", script: "scripts/fig.py", run: 2, stream: "out", text: "two\n" });
    __receive({ type: "script_output", script: "scripts/fig.py", run: 2, stream: "err", text: "warn\n" });
    expect(get().script?.live).toEqual({ run: 2, out: "one\ntwo\n", err: "warn\n" });
    __receive(done("scripts/fig.py"));
    expect(get().script?.live).toBeNull();
    expect(get().script?.result?.err).toBe("boom");
  });

  test("output for another script, or an older run, is not appended", () => {
    set({
      script: { path: "scripts/fig.py", running: false, result: null, live: null, changedByAgent: false },
    });
    __receive({ type: "script_start", script: "scripts/fig.py", run: 3, by: "writer" });
    __receive({ type: "script_output", script: "scripts/other.py", run: 3, stream: "out", text: "no\n" });
    __receive({ type: "script_output", script: "scripts/fig.py", run: 2, stream: "out", text: "late\n" });
    expect(get().script?.live).toEqual({ run: 3, out: "", err: "" });
  });

  test("the agent rewriting a script that failed here offers a rerun", () => {
    set({
      script: {
        path: "scripts/fig.py", running: false, changedByAgent: false, live: null,
        result: { ...done("scripts/fig.py"), type: undefined } as any,
      },
    });
    __receive({ type: "files_changed", paths: ["scripts/fig.py"], byAgent: true });
    expect(get().script?.changedByAgent).toBe(true);
  });
});

// --- collaboration ----------------------------------------------------------

describe("what the interface is told about collaboration", () => {
  test("nobody else in it means an empty list, not a placeholder", () => {
    // The strip draws nothing at all in this state. An empty row labelled
    // "collaborators" on a project with no collaborators is a permanent
    // reminder of a feature you are not using.
    set({ collaborators: [] });
    expect(get().collaborators).toEqual([]);
  });

  test("connecting and offline are different things", () => {
    // "offline" is a warning, and showing one before the first socket has
    // had a chance to open would make every session start with an alarm.
    set({ connection: "connecting" });
    expect(get().connection).toBe("connecting");
    set({ connection: "offline" });
    expect(get().connection).toBe("offline");
  });

  test("a collaborator carries where they are and whether they are working", () => {
    set({
      collaborators: [
        { clientId: 7, name: "Priya", colour: "#3FC6D2",
          path: "chapters/04_results.tex", line: 112, active: true },
      ],
    });
    const [person] = get().collaborators;
    expect(person.name).toBe("Priya");
    expect(person.path).toBe("chapters/04_results.tex");
    expect(person.active).toBe(true);
  });
});

/** A notice is news; an error is a failure.
 *
 *  The agent emits a `notice` when a permission card has gone ten minutes
 *  without an answer and it has denied on the writer's behalf. Neither the
 *  transcript nor this reducer had a case for the type, so the one moment
 *  the app decides something on the writer's behalf was the one moment it
 *  told them nothing.
 */
describe("a notice reaches the panel and keeps its tone", () => {
  test("a notice event becomes a plain item", () => {
    set({ chat: [] });
    __receive({ type: "notice", message: "NextTex waited 10 minutes and said no." });
    const [only] = get().chat;
    expect(only.kind).toBe("notice");
    expect(only).toMatchObject({ tone: "plain" });
  });

  test("an error event is still red", () => {
    set({ chat: [] });
    __receive({ type: "error", message: "The connection ended." });
    expect(get().chat[0]).toMatchObject({ kind: "notice", tone: "error" });
  });

  test("a replayed notice keeps the tone it was recorded with", () => {
    replayTranscript([
      { kind: "notice", text: "said no", tone: "plain" },
      { kind: "notice", text: "broke", tone: "error" },
    ]);
    expect(get().chat.map((item: any) => item.tone)).toEqual(["plain", "error"]);
  });

  test("a notice recorded before tones existed reads as an error", () => {
    // Every notice in an existing transcript came from an `error` event,
    // so an absent tone is red rather than plain.
    replayTranscript([{ kind: "notice", text: "old" }]);
    expect(get().chat[0]).toMatchObject({ tone: "error" });
  });

  test("a reload while an answer streams keeps what was said and carries on", () => {
    // The page came back from a transcript that had the question and not
    // the answer, and said "interrupted when NextTex restarted" over a turn
    // that was still running. The server now reads back what has been
    // said, marked live, and says whether a turn runs.
    replayTranscript(
      [{ kind: "user", text: "Take your time." }, { kind: "claude", text: "Working on it.", live: true }],
      { running: true },
    );
    const chat = get().chat;
    expect(chat.map((item: any) => item.kind)).toEqual(["user", "claude"]);
    expect(chat[1]).toMatchObject({ text: "Working on it.", streaming: true });
    // The rest of the answer lands in the same message, not a second one.
    __receive({ type: "text", text: " Done." });
    __receive({ type: "done" });
    const after = get().chat;
    expect(after.map((item: any) => item.kind)).toEqual(["user", "claude"]);
    expect(after[1]).toMatchObject({ text: "Working on it. Done.", streaming: false });
  });

  test("a continued conversation is not read as an interrupted one", () => {
    // The line saying it was continued comes after the last turn's end,
    // and was taken for that turn's last row: every continued conversation
    // came back saying its answer was interrupted by a restart.
    replayTranscript([
      { kind: "user", text: "Tighten the abstract" }, { kind: "claude", text: "Done." }, { kind: "turn_end" },
      { kind: "notice", text: "Continued. Claude remembers this conversation.", tone: "continued" },
    ]);
    const chat = get().chat;
    expect(chat.at(-1)).toMatchObject({ kind: "notice", tone: "continued" });
    expect(chat.some((item: any) => /interrupted/.test(item.text ?? ""))).toBe(false);
  });

  test("a turn with no end is still interrupted when nothing is running", () => {
    replayTranscript([{ kind: "user", text: "hello" }, { kind: "turn_end" }, { kind: "user", text: "again" }]);
    expect(get().chat.at(-1)).toMatchObject({ kind: "notice", tone: "error" });
    expect((get().chat.at(-1) as any).text).toMatch(/TexBang/);
    replayTranscript(
      [{ kind: "user", text: "hello" }, { kind: "turn_end" }, { kind: "user", text: "again" }],
      { running: true },
    );
    expect(get().chat.at(-1)).toMatchObject({ kind: "user" });
  });

  test("reading a transcript without replaying it leaves the live conversation alone", () => {
    // A past conversation is drawn from the same rows and must not touch
    // the store: the live conversation is what the store holds.
    replayTranscript([{ kind: "user", text: "the live one" }, { kind: "turn_end" }]);
    const past = chatFromTranscript([
      { kind: "user", text: "an old question" },
      { kind: "permission", id: "p1", tool: "Bash", decision: "auto" },
    ]);
    expect(past.map((item: any) => item.kind)).toEqual(["user", "permission"]);
    // The decision travels as recorded, so a tool that ran without asking
    // is not turned into a refusal by a default branch.
    expect(past[1]).toMatchObject({ decision: "auto" });
    expect(get().chat.map((item: any) => item.kind)).toEqual(["user", "turn_end"]);
    expect(get().chat[0]).toMatchObject({ text: "the live one" });
  });
});

/** What the agent is doing, taken from the events rather than guessed at.
 *
 *  The panel used to work this out by walking the whole transcript
 *  backwards on every render, which is twenty walks a second while an
 *  answer streams, and it could not tell a call that had finished from one
 *  still running because nothing said a call had finished. A turn that spent
 *  twenty seconds inside one tool showed the same line throughout and read
 *  as a turn that had stopped.
 */
describe("what the agent is doing", () => {
  test("a turn starts with nothing being done", () => {
    __receive({ type: "turn_start", prompt: "go" });
    expect(get().thinking).toBe(true);
    expect(get().activity).toBeNull();
  });

  test("a tool call becomes the activity, and finishing clears it", () => {
    __receive({ type: "turn_start", prompt: "go" });
    __receive({
      type: "tool_use", id: "t1", name: "Read",
      input: { file_path: "chapters/02_theory.tex" },
    });
    expect(get().activity).toMatchObject({
      kind: "tool", id: "t1", name: "Read",
    });
    __receive({ type: "tool_done", id: "t1", name: "Read", ms: 1200, ok: true });
    expect(get().activity).toBeNull();
  });

  test("a completion records how long the call took, on its own row", () => {
    __receive({ type: "turn_start", prompt: "go" });
    __receive({ type: "tool_use", id: "t2", name: "Bash", input: { command: "latexmk" } });
    __receive({ type: "tool_done", id: "t2", name: "Bash", ms: 4300, ok: false });
    const row: any = get().chat.find((item: any) => item.id === "t2");
    expect(row).toMatchObject({ ms: 4300, ok: false });
  });

  test("a completion whose id does not line up still clears the line", () => {
    // The id in the hook is the CLI's and the id on the row is the
    // assistant message's. They are believed to be the same string and that
    // cannot be proved from the SDK, so a mismatch has to cost a duration
    // rather than an activity line that never clears.
    __receive({ type: "turn_start", prompt: "go" });
    __receive({ type: "tool_use", id: "row-id", name: "Grep", input: { pattern: "x" } });
    __receive({ type: "tool_done", id: "other-id", name: "Grep", ms: 90, ok: true });
    expect(get().activity).toBeNull();
  });

  test("thinking is an activity with no text to it", () => {
    __receive({ type: "turn_start", prompt: "go" });
    __receive({ type: "thinking" });
    expect(get().activity).toMatchObject({ kind: "thinking", label: "Thinking" });
    __receive({ type: "thinking_end", ms: 6000 });
    expect(get().activity).toBeNull();
  });

  test("done clears it whatever was happening", () => {
    __receive({ type: "turn_start", prompt: "go" });
    __receive({ type: "tool_use", id: "t3", name: "Read", input: {} });
    __receive({ type: "done", subtype: "success" });
    expect(get().activity).toBeNull();
    expect(get().thinking).toBe(false);
  });

  test("the files edited this turn are kept, once each, until the next turn", () => {
    // The source strip draws the pen underline on these while the turn
    // runs: the one place the pen appears on a strip, and it has to say
    // "in this turn", not "ever".
    __receive({ type: "turn_start", prompt: "go" });
    __receive({ type: "edit", id: "e1", path: "main.tex", before: "a", after: "ab" });
    __receive({ type: "edit", id: "e2", path: "main.tex", before: "ab", after: "abc" });
    __receive({ type: "edit", id: "e3", path: "chapters/02.tex", before: "", after: "x" });
    expect(get().turnEdits).toEqual(["main.tex", "chapters/02.tex"]);
    __receive({ type: "done", subtype: "success" });
    expect(get().turnEdits).toEqual(["main.tex", "chapters/02.tex"]);
    __receive({ type: "turn_start", prompt: "again" });
    expect(get().turnEdits).toEqual([]);
  });
});

/** The model's plan for the turn, which used to be discarded as plumbing. */
describe("the plan for a turn", () => {
  const write = (todos: any[]) =>
    __receive({ type: "tool_use", id: `p${Math.random()}`, name: "TodoWrite", input: { todos } });

  test("a TodoWrite becomes a plan rather than a tool row", () => {
    __receive({ type: "turn_start", prompt: "go" });
    write([
      { content: "Read the theory chapter", status: "completed" },
      { content: "Rewrite the second paragraph", status: "in_progress" },
      { content: "Rebuild and check", status: "pending" },
    ]);
    const plans = get().chat.filter((item: any) => item.kind === "plan");
    expect(plans).toHaveLength(1);
    expect((plans[0] as any).items.map((i: any) => i.state)).toEqual([
      "done", "active", "pending",
    ]);
    expect(get().chat.some((item: any) => item.name === "TodoWrite")).toBe(false);
  });

  test("a revised plan replaces the one on screen", () => {
    __receive({ type: "turn_start", prompt: "go" });
    write([{ content: "One", status: "pending" }]);
    write([
      { content: "One", status: "completed" },
      { content: "Two", status: "in_progress" },
    ]);
    const plans = get().chat.filter((item: any) => item.kind === "plan");
    expect(plans).toHaveLength(1);
    expect((plans[0] as any).items).toHaveLength(2);
  });

  test("and moves to the end, where the reader is looking", () => {
    // In place, the plan stayed where it first appeared, so a turn with
    // any output at all scrolled it away and the panel was carrying a list
    // of what it intended to do somewhere nobody could see it.
    __receive({ type: "turn_start", prompt: "go" });
    write([{ content: "One", status: "in_progress" }]);
    __receive({ type: "tool_use", id: "r1", name: "Read", input: { file_path: "a.tex" } });
    __receive({ type: "tool_done", id: "r1", name: "Read", ms: 10, ok: true });
    write([{ content: "One", status: "completed" }]);
    const chat = get().chat;
    expect(chat[chat.length - 1].kind).toBe("plan");
  });

  test("the id is kept, so the row is reused rather than replaced", () => {
    __receive({ type: "turn_start", prompt: "go" });
    write([{ content: "One", status: "pending" }]);
    const first = get().chat.find((item: any) => item.kind === "plan")!.id;
    write([{ content: "One", status: "completed" }]);
    expect(get().chat.find((item: any) => item.kind === "plan")!.id).toBe(first);
  });

  test("the plan belongs to its turn and does not outlive it", () => {
    __receive({ type: "turn_start", prompt: "go" });
    write([{ content: "One", status: "pending" }]);
    __receive({ type: "done", subtype: "success" });
    __receive({ type: "turn_start", prompt: "and again" });
    expect(get().chat.some((item: any) => item.kind === "plan")).toBe(false);
  });

  test("an empty or unrecognised list draws nothing", () => {
    __receive({ type: "turn_start", prompt: "go" });
    write([]);
    write([{ status: "pending" }]);
    expect(get().chat.some((item: any) => item.kind === "plan")).toBe(false);
  });
});

/** R-053 and R-054: what the panel shows for a turn, in every window.
 *
 *  Two halves of the same record. A question typed in one window appeared
 *  only there, because the bubble was pushed by the composer rather than by
 *  the event saying a turn had started; and whether a turn ended was
 *  guessed from the shape of its last row.
 */
describe("a question, in every window that is open", () => {
  test("a turn that starts elsewhere brings its question with it", () => {
    set({ chat: [], thinking: false });
    __receive({ type: "turn_start", prompt: "Reword the abstract." });
    const said: any[] = get().chat.filter((item) => item.kind === "user");
    expect(said).toHaveLength(1);
    expect(said[0].text).toBe("Reword the abstract.");
  });

  test("the window that asked does not show the question twice", () => {
    // The composer draws it at once, marked pending, because waiting for
    // the round trip is a visible delay on the writer's own typing.
    set({
      chat: [{ kind: "user", id: "u1", text: "Reword the abstract.",
               at: Date.now(), pending: true } as any],
      thinking: false,
    });
    __receive({ type: "turn_start", prompt: "Reword the abstract." });
    const said: any[] = get().chat.filter((item) => item.kind === "user");
    expect(said).toHaveLength(1);
    expect(said[0].id).toBe("u1");
    expect(said[0].pending).toBe(false);
  });

  test("a question already answered is not adopted by the next turn", () => {
    set({
      chat: [{ kind: "user", id: "u1", text: "The first one", at: Date.now() } as any],
      thinking: false,
    });
    __receive({ type: "turn_start", prompt: "The second one" });
    const said: any[] = get().chat.filter((item) => item.kind === "user");
    expect(said.map((item: any) => item.text)).toEqual([
      "The first one", "The second one",
    ]);
  });
});

describe("whether a transcript stopped in the middle", () => {
  test("a turn that says it ended is not called interrupted", () => {
    // The shape that used to be read as an interruption: the ordinary
    // shape of a turn that did exactly what it was asked.
    replayTranscript([
      { kind: "user", text: "Add a sentence." },
      { kind: "tool", name: "Edit", input: { file_path: "main.tex" } },
      { kind: "turn_end" },
    ] as any);
    const notices: any[] = get().chat.filter((item) => item.kind === "notice");
    expect(notices).toHaveLength(0);
  });

  test("a turn with no full stop after it is", () => {
    replayTranscript([
      { kind: "user", text: "Add a sentence." },
      { kind: "turn_end" },
      { kind: "user", text: "And another." },
      { kind: "tool", name: "Edit", input: { file_path: "main.tex" } },
    ] as any);
    const notices: any[] = get().chat.filter((item) => item.kind === "notice");
    expect(notices).toHaveLength(1);
    expect(notices[0].text).toMatch(/interrupted|中断/);
  });

  test("a transcript written before the full stop existed reads as it did", () => {
    replayTranscript([
      { kind: "user", text: "What does a label do?" },
      { kind: "claude", text: "It attaches a name." },
    ] as any);
    expect(get().chat.filter((item: any) => item.kind === "notice")).toHaveLength(0);
  });
});

describe("the share's state, from its events", () => {
  test("every collab_peers event is newer than anything fetched before it", () => {
    const before = get().shareVersion;
    __receive({ type: "collab_peers", shared: true, me: "a", members: [], removed: true });
    expect(get().shareVersion).toBe(before + 1);
    expect(get().share?.removed).toBe(true);
  });
});

describe("a reconnection says which scripts are running", () => {
  // Q-034: a stream that dropped during a run came back with the tab
  // saying Running for ever, since `script_done` went out while it was away.
  test("a run that ended while the stream was away is lowered", () => {
    set({
      projectId: null,
      script: { path: "scripts/fig.py", running: true, result: null, live: null, changedByAgent: false },
    });
    __receive({ type: "script_state", running: [] });
    expect(get().script?.running).toBe(false);
  });

  test("a run that started while the stream was away is raised", () => {
    set({
      projectId: null,
      script: { path: "scripts/fig.py", running: false, result: null, live: null, changedByAgent: false },
    });
    __receive({ type: "script_state", running: ["scripts/fig.py"] });
    expect(get().script?.running).toBe(true);
  });

  test("a state that agrees changes nothing", () => {
    const script = { path: "scripts/fig.py", running: false, result: null, live: null, changedByAgent: false };
    set({ projectId: null, script });
    __receive({ type: "script_state", running: ["scripts/other.py"] });
    expect(get().script).toBe(script);
  });
});


describe("what a comment tool's row says it was done to", () => {
  test("the file its comments were read on, and the words a reply answered", () => {
    set({ comments: [{ id: "c1", quote: "hexane", path: "results.tex" } as any] });
    expect(summariseTool("mcp__nexttex__list_comments", { path: "results.tex" })).toBe("on results.tex");
    expect(summariseTool("mcp__nexttex__list_comments", {})).toBe("");
    expect(summariseTool("mcp__nexttex__reply_to_comment", { thread: "c1", text: "Yes." })).toBe("on hexane");
    expect(summariseTool("reply_to_comment", { thread: "gone", text: "Yes." })).toBe("");
  });
});

/** A turn the agent began without anyone here asking, reported by another
 *  Claude session: it is drawn as where it came from, never as a question,
 *  and never takes the place of one this tab is still sending. */
describe("a turn nobody here asked for", () => {
  const origin = { kind: "peer", label: "A message from nx-a", name: "nx-a", text: "Done." };

  test("it is an injected line and a running turn, not a question", () => {
    set({ chat: [] });
    __receive({ type: "turn_start", prompt: "", origin });
    const chat = get().chat;
    expect(chat.map((item) => item.kind)).toEqual(["injected"]);
    expect(chat[0]).toMatchObject({ label: "A message from nx-a", name: "nx-a", text: "Done." });
    expect(get().thinking).toBe(true);
  });

  test("a question this tab is sending keeps its bubble", () => {
    set({ chat: [{ kind: "user", id: "q", text: "mine", at: 1, pending: true }] });
    __receive({ type: "turn_start", prompt: "", origin });
    const chat = get().chat;
    expect(chat[0]).toMatchObject({ kind: "user", text: "mine", pending: true });
    expect(chat[1].kind).toBe("injected");
  });

  test("where it came from, said at its end, is written onto the line", () => {
    set({ chat: [] });
    __receive({ type: "turn_start", prompt: "", origin: { kind: "unknown", label: "A message arrived", name: "", text: "" } });
    __receive({ type: "turn_origin", origin });
    expect(get().chat[0]).toMatchObject({ kind: "injected", label: "A message from nx-a", name: "nx-a", text: "Done." });
  });

  test("the record replays it as the same line", () => {
    const chat = chatFromTranscript([
      { kind: "injected", label: "A message from nx-a", name: "nx-a", text: "Done." },
      { kind: "claude", text: "Passing it on." },
      { kind: "turn_end" },
    ]);
    expect(chat.map((item) => item.kind)).toEqual(["injected", "claude", "turn_end"]);
  });
});

describe("an edit the transcript cut to its changed lines", () => {
  test("carries how many lines went from the top, so Show lands in the file", () => {
    // server/transcript.py's compaction keeps an old edit's changed lines
    // with three of context, and says how many it cut above them.
    const [cut, whole] = chatFromTranscript([
      { kind: "edit", id: "e1", path: "letter.tex", from_line: 97,
        before: "a\nb\nc\nold\nd\ne\nf", after: "a\nb\nc\nnew\nd\ne\nf" },
      { kind: "edit", id: "e2", path: "letter.tex", before: "x\n", after: "y\n" },
    ]) as any[];
    expect(cut).toMatchObject({ kind: "edit", fromLine: 97, added: 1, removed: 1 });
    expect(firstChangedLine(cut.before, cut.after) + cut.fromLine).toBe(
      firstChangedLine("a\nb\nc\nold", "a\nb\nc\nnew") + 97,
    );
    expect(whole.fromLine).toBeUndefined();
  });
});

test("project access follows member changes and the reconnect snapshot", () => {
  const version = get().membersVersion;
  __receive({ type: "members_changed", myRole: "viewer", canEdit: false });
  expect(get().canEdit).toBe(false);
  expect(get().projectRole).toBe("viewer");
  expect(get().membersVersion).toBe(version + 1);
  __receive({ type: "project_access", myRole: "editor", canEdit: true });
  expect(get().canEdit).toBe(true);
  expect(get().projectRole).toBe("editor");
  __receive({ type: "project_access", myRole: "owner", canEdit: true });
});
