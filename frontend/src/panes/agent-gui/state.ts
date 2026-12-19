/** The browser knows one small protocol. Vendor sessions, credentials and
 *  device paths stay in the sandbox. No transcript is shared between tabs. */
export type Model = { id: string; name: string };
export type Command = { name: string; description: string };
export type Prompt = { type: "prompt"; text: string; attachments: string[] };
export type Answer = {
  type: "answer";
  id: string;
  value: "allow" | "deny";
  answers?: Record<string, string>;
};
export type Outgoing =
  | Prompt
  | Answer
  | { type: "model"; model: string }
  | { type: "new" | "cancel" };
export type Send = (message: Outgoing) => boolean;

export type Question = { id: string; question: string; options: string[]; multiSelect?: boolean };
export type Request =
  | { type: "permission"; id: string; title: string; detail: string }
  | { type: "question"; id: string; questions: Question[] };
export type Tool = {
  type: "tool";
  id: string;
  name: string;
  detail: string;
  path?: string;
  status: "running" | "completed" | "failed";
  output?: string;
};
export type Change = { type: "diff"; id?: string; path?: string; diff: string };
type Usage = { type: "usage"; inputTokens: number; outputTokens: number };
type TurnEnd = { type: "done"; status: "completed" | "interrupted" | "failed"; message?: string };
export type Row =
  | { type: "user"; text: string; attachments?: string[] }
  | { type: "text"; text: string }
  | Tool
  | Change
  | TurnEnd
  | { type: "error"; message: string };

type Event =
  | Row
  | Request
  | Usage
  | { type: "commands"; commands: Command[] }
  | { type: "ready" | "models"; models: Model[]; model: string }
  | { type: "started" | "reset" }
  | { type: "answered"; id: string };

export type Snapshot = {
  type: "snapshot";
  events: Event[];
  ready: boolean;
  busy: boolean;
  models: Model[];
  model: string;
  commands?: Command[];
};

export type Session = {
  rows: Row[];
  pending: Request[];
  ready: boolean;
  busy: boolean;
  models: Model[];
  model: string;
  commands: Command[];
  usage: Usage | null;
};

export const emptySession: Session = {
  rows: [], pending: [], ready: false, busy: false,
  models: [], model: "", commands: [], usage: null,
};

function updateRows(rows: Row[], event: Row): Row[] {
  const last = rows.at(-1);
  if (event.type === "text" && last?.type === "text") {
    return [...rows.slice(0, -1), { type: "text", text: last.text + event.text }];
  }
  // An update may arrive after a sibling tool has already started. Codex
  // replaces one aggregate patch per turn. Other adapters identify edits.
  if (event.type === "tool" || event.type === "diff") {
    for (let i = rows.length - 1; i >= 0; i--) {
      const row = rows[i];
      if (row.type === "user" || row.type === "done") break;
      if (row.type === event.type && row.id === event.id) {
        const next = rows.slice();
        next[i] = row.type === "tool" && event.type === "tool"
          ? { ...row, ...event, detail: event.detail || row.detail, name: event.name || row.name }
          : event;
        return next;
      }
    }
  }
  return [...rows, event];
}

export function receive(state: Session, event: Event | Snapshot): Session {
  switch (event.type) {
    case "snapshot": {
      // A reconnect replaces the entire history, including partially
      // streamed turns and decisions another browser may have answered.
      const replay = event.events.reduce<Session>(receive, emptySession);
      return {
        ...replay,
        ready: event.ready, busy: event.busy,
        models: event.models ?? replay.models, model: event.model ?? replay.model,
        commands: event.commands ?? replay.commands,
      };
    }
    case "reset":
      return emptySession;
    case "ready":
    case "models":
      return {
        ...state, ready: state.ready || event.type === "ready",
        models: event.models ?? state.models, model: event.model ?? state.model,
      };
    case "commands":
      return { ...state, commands: event.commands };
    case "started":
      return { ...state, busy: true };
    case "permission":
    case "question":
      return { ...state, pending: [...state.pending.filter((r) => r.id !== event.id), event] };
    case "answered":
      return { ...state, pending: state.pending.filter((r) => r.id !== event.id) };
    case "usage":
      return { ...state, usage: event };
    case "done": {
      const rows = state.rows.slice();
      for (let i = rows.length - 1; i >= 0; i--) {
        const row = rows[i];
        if (row.type === "user" || row.type === "done") break;
        if (row.type === "tool" && row.status === "running") rows[i] = { ...row, status: "failed" };
      }
      rows.push(event);
      return { ...state, busy: false, pending: [], rows };
    }
    case "user":
    case "text":
    case "tool":
    case "diff":
    case "error":
      return { ...state, rows: updateRows(state.rows, event) };
    default:
      return state;
  }
}
