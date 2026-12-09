import { useCallback, useEffect, useRef, useState } from "react";
import type { LineContext, PreviewIntent, SourceJump } from "./preview-navigation";
import { pageWindowUrl, type PreviewFormat } from "./page-window";

const token = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
const isToken = (value: unknown): value is string => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
const scopeKey = (project: string, document: string) => `nexttex.reader.v1.${JSON.stringify([project, document])}`;
const resumedEntry = () => ["reload", "back_forward"].includes(
  (performance.getEntriesByType?.("navigation")[0] as PerformanceNavigationTiming | undefined)?.type ?? "",
);

function stored(key: string) {
  try { return sessionStorage.getItem(key); } catch { return null; }
}
function remember(key: string, value: string) {
  try { sessionStorage.setItem(key, value); } catch { /* Storage can be disabled. */ }
}

let thisEditor = "";
function editorTab() {
  if (!thisEditor) {
    const saved = resumedEntry() && stored("nexttex.editor.tab");
    thisEditor = isToken(saved) ? saved : token();
    remember("nexttex.editor.tab", thisEditor);
  }
  return thisEditor;
}

/** A normal link can be copied. Only an actual open gets a short-lived local
 * fragment (never sent over HTTP), which the reader removes on arrival. */
export function readerLaunchUrl(project: string, document: string, format: PreviewFormat) {
  return `${pageWindowUrl(project, document, format)}#nx-reader=${editorTab()}.${Date.now().toString(36)}`;
}
function launchOwner() {
  const match = /^#nx-reader=([0-9a-f]{32})\.([a-z0-9]+)$/.exec(location.hash);
  if (!match) return "";
  const url = new URL(location.href);
  url.hash = "";
  url.searchParams.delete("token");
  history.replaceState(history.state, "", url);
  const age = Date.now() - parseInt(match[2], 36);
  return age >= 0 && age <= 120_000 ? match[1] : "";
}

type Wire = {
  kind: "online" | "offline" | "discover" | "offer" | "join" | "leave" | "ready" | "forward" | "reverse" | "typing" | "typed";
  reader?: string; session?: string; editor?: string; instance?: string; seq?: number; joined?: boolean;
  intent?: PreviewIntent; jump?: SourceJump; request?: number;
};
type Port = Pick<BroadcastChannel, "onmessage" | "postMessage" | "close">;
const openPort = (scope: string): Port | null => {
  try { return new BroadcastChannel(scope); } catch { return null; }
};
const integer = (x: unknown, min = 1): x is number => Number.isSafeInteger(x) && (x as number) >= min && (x as number) <= 0x7fffffff;
const relative = (x: unknown): x is string => typeof x === "string" && x.length > 0 && x.length <= 4096
  && !/^[A-Za-z]:|[\\\x00-\x1f\x7f]/.test(x) && x.split("/").every((part) => part && part !== "." && part !== "..");
const text = (value: unknown, limit: number) => typeof value === "string" ? value.slice(0, limit) : undefined;
function context(c?: LineContext): LineContext | undefined {
  if (c && integer(c.start) && Array.isArray(c.lines) && c.lines.length <= 5
    && c.lines.every((line) => typeof line === "string" && /^[0-9a-f]{16}$/.test(line))) {
    return { start: c.start, lines: c.lines.slice() };
  }
}
function boundedIntent(value: PreviewIntent | undefined, document: string): PreviewIntent | null {
  if (!value || value.document !== document || !relative(value.path) || !integer(value.line) || !integer(value.column, 0)) return null;
  const pdf = value.pdf;
  return {
    document, path: value.path, line: value.line, column: value.column,
    text: text(value.text, 256), word: text(value.word, 128), context: context(value.context),
    scalar: integer(value.scalar) ? value.scalar : undefined,
    pdf: pdf && integer(pdf.line) && integer(pdf.column, 0) && typeof pdf.text === "string"
      ? { line: pdf.line, column: pdf.column, text: pdf.text.slice(0, 512) } : undefined,
    gentle: value.gentle === true, afterBuild: value.afterBuild === true,
    since: Number.isSafeInteger(value.since) && value.since! > 0 ? value.since : undefined,
    pdfBuild: integer(value.pdfBuild) ? value.pdfBuild : undefined,
    htmlOnly: value.htmlOnly === true,
  };
}
function boundedJump(value: SourceJump | undefined, document: string): SourceJump | null {
  if (!value || value.document !== document || !relative(value.path) || !integer(value.line)) return null;
  const { hint } = value;
  const html = hint?.html;
  const mapped = context(html?.context);
  return {
    document, path: value.path, line: value.line, hint: hint && typeof hint.word === "string" ? {
      word: hint.word.slice(0,128), before: typeof hint.before === "string" ? hint.before.slice(-128) : undefined,
      after: text(hint.after,128), plain: hint.plain === true,
      html: html && mapped && integer(html.column) && integer(html.endLine)
        ? { context: mapped, column: html.column, endLine: html.endLine } : undefined,
    } : undefined,
  };
}

type EditorJump = (jump: SourceJump, isCurrent: () => boolean) => void;
type Subscription = { session: string; reverse: number; typing: number; seen: number };
type EditorPosition = (reason?: "typing") => PreviewIntent | null | undefined;
type BuildPhase = "start" | "done" | "failed";
const LEASE = 90_000;
/** Each mounted editor has a fresh instance as well as its refresh-stable tab
 * identity. Packets for a previous mount or a previous Follow action expire. */
export class EditorFollow {
  readonly instance = token();
  private readers = new Map<string, Subscription>();
  private seq = 0;
  private latest: PreviewIntent | null = null;
  private present = true;
  private closed = false;
  constructor(private port: Port, private document: string, private editor: string,
    private navigate: EditorJump, private current: EditorPosition) {
    port.onmessage = (event) => this.receive(event.data as Wire);
    this.announce();
  }
  private send(message: Wire) {
    this.port.postMessage({ ...message, editor: this.editor, instance: this.instance });
  }
  announce = () => { if (!this.closed) { this.present = true; this.send({ kind: "online" }); } };
  suspend = () => { this.present = false; this.readers.clear(); this.send({ kind: "offline" }); };
  private receive(m: Wire) {
    if (!this.present || !m || !isToken(m.reader) || !isToken(m.session)) return;
    const { reader, session } = m;
    const subscription = this.readers.get(reader);
    if (m.kind === "discover") {
      if (subscription?.session === session) subscription.seen = Date.now();
      this.send({ kind: "offer", reader, session, joined: subscription?.session === session });
      return;
    }
    if (m.editor !== this.editor || m.instance !== this.instance) return;
    if (m.kind === "join") {
      if (subscription?.session !== session) this.readers.set(reader, { session, reverse: 0, typing: 0, seen: Date.now() });
      this.send({ kind: "ready", reader, session });
      if (subscription?.session !== session) {
        const current = this.current();
        const intent = boundedIntent((current === undefined ? this.latest : current) ?? undefined, this.document);
        if (intent) this.send({ kind: "forward", reader, session, seq: ++this.seq, intent });
      }
      return;
    }
    if (!subscription || subscription.session !== session) return;
    if (m.kind === "typing" && integer(m.request) && m.request > subscription.typing) {
      subscription.typing = m.request;
      const intent = boundedIntent(this.current("typing") ?? undefined, this.document);
      this.send({ kind: "typed", reader, session, request: m.request,
        intent: intent?.gentle && intent.htmlOnly && intent.since ? intent : undefined });
      return;
    }
    if (m.kind === "leave") this.readers.delete(reader);
    if (m.kind !== "reverse" || !integer(m.seq) || m.seq <= subscription.reverse) return;
    const jump = boundedJump(m.jump, this.document);
    if (!jump) return;
    const seq = m.seq;
    subscription.reverse = seq;
    // Receiving a reverse packet calls the source opener only. A subsequent
    // forward command is a distinct action, even on this very same line.
    this.navigate(jump, () => this.readers.get(reader) === subscription && subscription.reverse === seq);
  }
  forward(value: PreviewIntent) {
    const intent = boundedIntent(value, this.document);
    if (!intent) return;
    this.latest = intent;
    const seq = ++this.seq;
    for (const [reader, sub] of this.readers) {
      if (Date.now() - sub.seen > LEASE) { this.readers.delete(reader); continue; }
      this.send({ kind: "forward", reader, session: sub.session, seq, intent });
    }
  }
  close() { if (!this.closed) { this.suspend(); this.closed = true; this.port.close(); } }
}

export function useEditorFollow(project: string | null, document: string | null, onNavigate: EditorJump,
  current?: EditorPosition) {
  const peer = useRef<EditorFollow | null>(null);
  const callbacks = useRef({ onNavigate, current });
  callbacks.current = { onNavigate, current };
  useEffect(() => {
    if (!project || !document) return;
    const port = openPort(scopeKey(project, document));
    if (!port) return;
    const editor = new EditorFollow(port, document, editorTab(), (jump, live) => callbacks.current.onNavigate(jump, live),
      (reason) => callbacks.current.current?.(reason));
    peer.current = editor;
    window.addEventListener("pagehide", editor.suspend);
    window.addEventListener("pageshow", editor.announce);
    return () => {
      peer.current = null; editor.close();
      window.removeEventListener("pagehide", editor.suspend);
      window.removeEventListener("pageshow", editor.announce);
    };
  }, [project, document]);
  return useCallback((value: PreviewIntent) => peer.current?.forward(value), []);
}

type LinkStatus = "off" | "searching" | "waiting" | "ambiguous" | "connected" | "unsupported";
type ReaderView = { status: LinkStatus; intent: PreviewIntent | null; lease?: string };
const OFF: ReaderView = { status: "off", intent: null };
type Offer = { editor: string; seen: number };

export class ReaderFollow {
  private reader = token();
  private session = token();
  private offers = new Map<string, Offer>();
  private instance = "";
  private joining = "";
  private sent = 0;
  private received = 0;
  private build: { request: number; done: boolean; intent?: PreviewIntent } | null = null;
  private status: LinkStatus = "searching";
  private closed = false;
  private settle: ReturnType<typeof setTimeout> | undefined;
  private pulse: ReturnType<typeof setInterval>;
  constructor(private port: Port, private document: string, private owner: string,
    private update: (view: ReaderView) => void, private pin: (editor: string) => void) {
    this.port.onmessage = (event) => this.receive(event.data as Wire);
    this.update({ status: "searching", intent: null });
    this.search();
    this.pulse = setInterval(() => this.search(), 4000);
  }
  private send(m: Wire) {
    this.port.postMessage({ ...m, reader: this.reader, session: this.session });
  }
  private setStatus(status: LinkStatus) {
    if (this.status === status) return;
    this.status = status; this.update({ status, intent: null, lease: status === "connected" ? this.session : undefined });
  }
  private clearPeer() {
    if (this.instance) this.send({ kind: "leave", editor: this.joining, instance: this.instance });
    this.instance = ""; this.joining = ""; this.received = 0; this.sent = 0; this.build = null;
    this.session = token();
  }
  private search() {
    this.send({ kind: "discover" });
    this.considerSoon();
  }
  private considerSoon() {
    if (this.settle !== undefined) return;
    // Collect direct-link candidates before selecting one: the fastest tab
    // to answer is not necessarily the editor this reader belongs to.
    this.settle = setTimeout(() => { this.settle = undefined; this.consider(); }, 300);
  }
  private consider() {
    for (const [id, offer] of this.offers) if (Date.now() - offer.seen > LEASE) this.offers.delete(id);
    const options = [...this.offers].filter(([, o]) => !this.owner || o.editor === this.owner);
    if (options.length !== 1) {
      if (this.instance) this.clearPeer();
      this.setStatus(options.length ? "ambiguous" : "waiting");
      return;
    }
    const [instance, offer] = options[0];
    if (this.instance === instance && this.status === "connected") return;
    if (this.instance && this.instance !== instance) this.clearPeer();
    this.instance = instance;
    this.joining = offer.editor;
    this.send({ kind: "join", editor: offer.editor, instance });
  }
  private receive(m: Wire) {
    if (this.closed || !m || !isToken(m.editor) || !isToken(m.instance)) return;
    if (m.kind === "online") { this.search(); return; }
    if (m.kind === "offline") {
      this.offers.delete(m.instance);
      if (this.instance === m.instance) { this.clearPeer(); this.setStatus("waiting"); }
      this.search(); return;
    }
    if (m.reader !== this.reader || m.session !== this.session) return;
    if (m.kind === "offer") {
      this.offers.set(m.instance, { editor: m.editor, seen: Date.now() });
      if (this.instance === m.instance && this.status === "connected" && !m.joined) {
        this.clearPeer(); this.setStatus("searching");
      }
      this.considerSoon(); return;
    }
    if (m.instance !== this.instance || (this.owner && this.owner !== m.editor)) return;
    if (m.kind === "ready") {
      this.owner = m.editor; this.pin(this.owner); this.setStatus("connected");
    }
    if (m.kind === "typed" && this.build && this.build.request === m.request && this.status === "connected") {
      const intent = boundedIntent(m.intent, this.document);
      if (!intent?.gentle || !intent.htmlOnly || !intent.since) { this.build = null; return; }
      this.build.intent = intent;
      this.finishBuild();
      return;
    }
    if (m.kind !== "forward" || this.status !== "connected" || !integer(m.seq) || m.seq <= this.received) return;
    const intent = boundedIntent(m.intent, this.document);
    if (intent) {
      if (!intent.gentle) this.build = null;
      this.received = m.seq; this.update({ status: "connected", intent, lease: this.session });
    }
  }
  // The editor might be viewing PDF with automatic PDF builds off. Only
  // its paired HTML reader sees these existing build events in that case.
  buildPhase(phase: BuildPhase) {
    if (phase === "failed" || this.status !== "connected" || this.closed) { this.build = null; return; }
    if (phase === "start") {
      const request = ++this.sent;
      this.build = { request, done: false };
      this.send({ kind: "typing", editor: this.owner, instance: this.instance, request });
    } else if (this.build) {
      this.build.done = true;
      this.finishBuild();
    }
  }
  private finishBuild() {
    if (!this.build?.done || !this.build.intent) return;
    this.update({ status: "connected", intent: this.build.intent, lease: this.session });
    this.build = null;
  }
  reverse(value: SourceJump, lease: string | undefined) {
    if (!this.instance || this.status !== "connected" || lease !== this.session) return;
    const jump = boundedJump(value, this.document);
    if (jump) {
      this.build = null;
      this.send({ kind: "reverse", editor: this.owner, instance: this.instance, seq: ++this.sent, jump });
    }
  }
  close() {
    if (this.closed) return;
    this.closed = true;
    this.clearPeer();
    clearTimeout(this.settle); clearInterval(this.pulse); this.port.close();
  }
}

type ReaderPreference = { owner: string; enabled: boolean };
const preferences = new Map<string, ReaderPreference>();
function preference(scope: string): ReaderPreference {
  const invitation = launchOwner();
  let saved = preferences.get(scope);
  if (!saved && resumedEntry()) {
    try {
      const previous = JSON.parse(stored(scope) ?? "null") as ReaderPreference | null;
      if (previous && (isToken(previous.owner) || previous.owner === "")) saved = { owner: previous.owner, enabled: previous.enabled === true };
    } catch { /* A new tab starts with Follow off. */ }
  }
  return invitation ? { owner: invitation, enabled: false } : saved ?? { owner: "", enabled: false };
}

export function useReaderFollow(project: string, document: string) {
  const [view, setView] = useState<ReaderView>(OFF);
  const peer = useRef<ReaderFollow | null>(null);
  const pref = useRef<ReaderPreference>({ owner: "", enabled: false });
  const scope = scopeKey(project, document);
  const save = useCallback(() => {
    preferences.set(scope, { ...pref.current });
    remember(scope, JSON.stringify(pref.current));
  }, [scope]);
  const start = useCallback(() => {
    peer.current?.close(); peer.current = null;
    if (!pref.current.enabled || !document) { setView(OFF); return; }
    const port = openPort(scope);
    if (!port) { setView({ status: "unsupported", intent: null }); return; }
    peer.current = new ReaderFollow(port, document, pref.current.owner, setView,
      (owner) => { pref.current.owner = owner; save(); });
  }, [scope, document, save]);
  useEffect(() => {
    if (!document) return;
    pref.current = preference(scope); save(); start();
    const suspend = () => { peer.current?.close(); peer.current = null; setView(OFF); };
    const resume = (event: PageTransitionEvent) => { if (event.persisted) start(); };
    window.addEventListener("pagehide", suspend);
    window.addEventListener("pageshow", resume);
    return () => {
      peer.current?.close(); peer.current = null;
      window.removeEventListener("pagehide", suspend); window.removeEventListener("pageshow", resume);
    };
  }, [scope, document, save, start]);
  return {
    ...view, enabled: view.status !== "off", connected: view.status === "connected", canFindAnother: !!pref.current.owner,
    toggle: (enabled: boolean) => { pref.current.enabled = enabled; save(); start(); },
    findAnother: () => { pref.current.owner = ""; save(); start(); },
    buildPhase: useCallback((phase: BuildPhase) => peer.current?.buildPhase(phase), []),
    reverse: useCallback((jump: SourceJump) => peer.current?.reverse(jump, view.lease), [view.lease]),
  };
}
