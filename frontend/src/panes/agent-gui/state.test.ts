import { describe, expect, test } from "vitest";
import { emptySession, receive, type Request, type Snapshot, type Tool } from "./state";

const permission: Request = { type: "permission", id: "p", title: "Edit?", detail: "main.tex" };
const tool: Tool = { type: "tool", id: "a", name: "read", detail: "main.tex", status: "running" };
const snapshot: Snapshot = {
  mode: "auto", effort: "", efforts: [], switching: false,
  type: "snapshot", ready: true, busy: true, model: "fast", models: [], events: [],
};

describe("GUI sessions", () => {
  test("a replay replaces local rows, commands, usage and pending decisions", () => {
    const first = receive(emptySession, {
      ...snapshot, events: [
        { type: "user", text: "hi" }, { type: "text", text: "hel" },
        { type: "text", text: "lo" }, permission,
        { type: "usage", inputTokens: 12, outputTokens: 3 },
      ],
      commands: [{ name: "review", description: "Review" }],
    });
    expect(first.rows).toEqual([{ type: "user", text: "hi" }, { type: "text", text: "hello" }]);
    expect(first.pending).toEqual([permission]);
    expect(first.usage?.inputTokens).toBe(12);
    expect(first.commands[0].name).toBe("review");
    const latest = receive(first, { ...snapshot, busy: false, events: [{ type: "text", text: "new" }] });
    expect(latest).toMatchObject({ rows: [{ type: "text", text: "new" }], pending: [], commands: [], usage: null });
    expect(receive(latest, { type: "reset" })).toEqual(emptySession);
  });

  test("parallel tools and aggregate patch updates stay within a single turn", () => {
    const first = receive(emptySession, {
      ...snapshot, events: [
        tool, { type: "diff", diff: "+a" }, { ...tool, id: "b" },
        { ...tool, status: "completed", detail: "", output: "ok" },
        { type: "diff", id: "edit", diff: "+independent" }, { type: "diff", diff: "+b" },
        { type: "done", status: "interrupted" }, tool, { type: "diff", diff: "+c" },
      ],
    });
    expect(first.rows).toEqual([
      { ...tool, status: "completed", output: "ok" }, { type: "diff", diff: "+b" },
      { ...tool, id: "b", status: "failed" }, { type: "diff", id: "edit", diff: "+independent" },
      { type: "done", status: "interrupted" }, tool, { type: "diff", diff: "+c" },
    ]);
    expect(receive(first, { type: "done", status: "failed" }).busy).toBe(false);
    expect(first.rows[5]).toEqual(tool);
  });

  test("a reply dismisses only its own question and a stopped turn dismisses all", () => {
    let session = receive(emptySession, { type: "started" });
    session = receive(session, permission);
    session = receive(session, { type: "question", id: "q", questions: [] });
    session = receive(session, { ...permission, title: "Replace?" });
    expect(session.pending).toHaveLength(2);
    session = receive(session, { type: "answered", id: "q" });
    expect(session.pending).toEqual([{ ...permission, title: "Replace?" }]);
    expect(receive(session, { type: "done", status: "interrupted" }).pending).toEqual([]);
  });
});
