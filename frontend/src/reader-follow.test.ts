import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EditorFollow, ReaderFollow, readerLaunchUrl } from "./reader-follow";
import { pageWindowUrl } from "./page-window";
import type { PreviewIntent, SourceJump } from "./preview-navigation";

type Packet = { kind: string; [key: string]: unknown };
class Bus {
  peers = new Set<TestPort>();
  messages: Packet[] = [];
  held: Packet[] | null = null;
  port() { const p = new TestPort(this); this.peers.add(p); return p; }
  send(sender: TestPort | null, packet: Packet) {
    this.messages.push(packet);
    if (this.held && packet.kind === "typed") { this.held.push(packet); return; }
    for (const peer of this.peers) if (sender !== peer) peer.onmessage?.call(peer as unknown as BroadcastChannel, new MessageEvent("message", { data: structuredClone(packet) }));
  }
}
class TestPort {
  onmessage: BroadcastChannel["onmessage"] = null;
  constructor(private bus: Bus) {}
  postMessage(m: Packet) { this.bus.send(this, m); }
  close() { this.bus.peers.delete(this); }
}
const doc = "论文/主 稿.tex";
const intent = (line: number): PreviewIntent => ({ document: doc, path: "章/方法.tex", line, column: 4, scalar: 5 });
const jump = (line: number): SourceJump => ({ document: doc, path: "章/方法.tex", line, hint: { word: "实验" } });
const editorA = "a".repeat(32), editorB = "b".repeat(32);
type Result = { status: string; intent: PreviewIntent | null; lease?: string };
let bus: Bus;
const all: Array<{ close: () => void }> = [];
function editor(id: string, current = 0) {
  const navigate = vi.fn();
  const peer = new EditorFollow(bus.port(), doc, id, navigate, () => current ? intent(current) : null);
  all.push(peer);
  return { peer, navigate };
}
function reader(owner = "") {
  const views: Result[] = [], pin = vi.fn();
  const peer = new ReaderFollow(bus.port(), doc, owner, (v) => views.push(v), pin);
  all.push(peer);
  const latest = () => views.at(-1)!;
  return { peer, views, pin, latest };
}
const settle = () => vi.advanceTimersByTime(305);
beforeEach(() => { vi.useFakeTimers(); bus = new Bus(); });
afterEach(() => { for (const p of all.splice(0)) p.close(); vi.useRealTimers(); });

describe("local reader pairing", () => {
  it("sends both directions only to the launching editor, independent of its pane's format", () => {
    const a = editor(editorA, 15), b = editor(editorB, 80);
    const ra = reader(editorA), rb = reader(editorB);
    settle();
    expect(ra.latest().intent?.line).toBe(15);
    expect(rb.latest().intent?.line).toBe(80);
    ra.peer.reverse(jump(23), ra.latest().lease);
    expect(a.navigate.mock.calls[0][0]).toMatchObject(jump(23));
    expect(b.navigate).not.toHaveBeenCalled();
    // Opening the source has no automatic return trip. An explicit request
    // immediately afterwards must work at exactly the same location.
    expect(ra.latest().intent?.line).toBe(15);
    a.peer.forward(intent(23));
    expect(ra.latest().intent?.line).toBe(23);
    a.peer.forward(intent(24));
    expect(ra.latest().intent?.line).toBe(24);
    expect(rb.latest().intent?.line).toBe(80);
  });

  it("discovers a unique matching editor and never guesses when several editors answer", () => {
    const a = editor(editorA);
    const b = editor(editorB);
    const both = reader(), missing = reader("d".repeat(32));
    settle();
    expect(both.latest().status).toBe("ambiguous");
    expect(missing.latest().status).toBe("waiting");
    expect(both.pin).not.toHaveBeenCalled();
    a.peer.forward(intent(44));
    expect(both.latest().intent).toBeNull();
    b.peer.close(); settle();
    expect(both.pin).toHaveBeenCalledWith(editorA);
    expect(both.latest().status).toBe("connected");
    expect(missing.latest().status).toBe("waiting");
  });

  it("keeps readers independently subscribed and invalidates a pending jump on detach", () => {
    const a = editor(editorA, 7), left = reader(editorA), right = reader(editorA);
    settle();
    left.peer.reverse(jump(12), left.latest().lease);
    const valid = a.navigate.mock.calls[0][1] as () => boolean;
    expect(valid()).toBe(true);
    left.peer.close();
    expect(valid()).toBe(false);
    a.peer.forward(intent(13));
    expect(left.latest().intent?.line).toBe(7);
    expect(right.latest().intent?.line).toBe(13);
  });

  it("uses recent typing only for the reader whose HTML build succeeded", () => {
    const caret = vi.fn((reason?: "typing") => reason === "typing"
      ? { ...intent(64), since: Date.now(), gentle: true, htmlOnly: true } : null);
    all.push(new EditorFollow(bus.port(), doc, editorA, vi.fn(), caret));
    const html = reader(editorA), other = reader(editorA); settle();
    caret.mockClear();
    html.peer.buildPhase("start");
    expect(caret).toHaveBeenCalledExactlyOnceWith("typing");
    expect(html.latest().intent).toBeNull();
    html.peer.buildPhase("done");
    expect(html.latest().intent).toMatchObject({ line: 64, htmlOnly: true, gentle: true });
    expect(other.latest().intent).toBeNull();
    const visits = html.views.length;
    caret.mockReturnValue(null);
    html.peer.buildPhase("start"); html.peer.buildPhase("done");
    expect(html.views).toHaveLength(visits);
  });

  it("accepts a late typing response after success and discards replies for superseded builds or actions", () => {
    const editor = new EditorFollow(bus.port(), doc, editorA, vi.fn(), (reason) => reason
      ? { ...intent(30), since: Date.now(), gentle: true, htmlOnly: true } : null);
    all.push(editor);
    const html = reader(editorA); settle();
    const late = () => {
      bus.held = []; html.peer.buildPhase("start");
      const [packet] = bus.held; bus.held = null;
      expect(packet).toBeTruthy();
      return packet;
    };
    const early = late();
    html.peer.buildPhase("failed");
    bus.send(null,early);
    expect(html.latest().intent).toBeNull();
    const old = late(), fresh = late();
    html.peer.buildPhase("done");
    bus.send(null,old);
    expect(html.latest().intent).toBeNull();
    bus.send(null,fresh);
    expect(html.latest().intent?.line).toBe(30);
    const stale = late();
    editor.forward(intent(38));
    html.peer.buildPhase("done"); bus.send(null,stale);
    expect(html.latest().intent?.line).toBe(38);
  });

  it("reconnects only the original tab after reload and rejects old sequence numbers and leases", () => {
    const a = editor(editorA, 3), r = reader(editorA);
    settle();
    const oldLease = r.latest().lease;
    a.peer.forward(intent(42));
    const early = bus.messages.filter((m) => m.kind === "forward").at(-1)!;
    a.peer.forward(intent(51));
    bus.send(null,early);
    expect(r.latest().intent?.line).toBe(51);
    a.peer.close(); settle();
    expect(r.latest()).toMatchObject({ status: "waiting", intent: null });
    editor(editorB, 60); settle();
    expect(r.latest().status).toBe("waiting");
    const reboot = editor(editorA, 70); settle();
    expect(r.latest().intent?.line).toBe(70);
    expect(r.latest().lease).not.toBe(oldLease);
    r.peer.reverse(jump(22), oldLease);
    bus.send(null,early);
    expect(reboot.navigate).not.toHaveBeenCalled();
    expect(r.latest().intent?.line).toBe(70);
    r.peer.reverse(jump(26), r.latest().lease);
    expect(reboot.navigate).toHaveBeenCalledOnce();
  });

  it("rejects other documents, absolute paths and parent traversals and sends only bounded excerpts", () => {
    const a = editor(editorA), r = reader(editorA); settle();
    a.peer.forward({ ...intent(3), document: "other.tex" });
    a.peer.forward({ ...intent(3), path: "/home/private.tex" });
    r.peer.reverse({ ...jump(3), path: "chapters/../secrets" }, r.latest().lease);
    expect(r.latest().intent).toBeNull();
    expect(a.navigate).not.toHaveBeenCalled();
    a.peer.forward({ ...intent(3), text: "a".repeat(9000), pdf: { line: 3, column: 2, text: "b".repeat(9000) },
      htmlOnly: true, since: 1_800_000_000_000, pdfBuild: 918 });
    expect(r.latest().intent?.text?.length).toBe(256);
    expect(r.latest().intent?.pdf?.text.length).toBe(512);
    expect(r.latest().intent?.path).toBe("章/方法.tex");
    expect(r.latest().intent?.scalar).toBe(5);
    expect(r.latest().intent).toMatchObject({ htmlOnly: true, since: 1_800_000_000_000, pdfBuild: 918 });
  });

  it("creates an editor-only open fragment while keeping the canonical link clean", () => {
    const direct = pageWindowUrl("p1", doc, "html");
    const actual = new URL(readerLaunchUrl("p1", doc, "html"), location.origin);
    expect(actual.pathname + actual.search).toBe(direct);
    expect(actual.hash).toMatch(/^#nx-reader=[a-f0-9]{32}\.[0-9a-z]+$/);
    expect(readerLaunchUrl("p1", doc, "pdf").split("#")[1]).toBe(actual.hash.slice(1));
  });
});
