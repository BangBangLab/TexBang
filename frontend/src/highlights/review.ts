import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, json, request } from "../http";
import { pick } from "../i18n";
import type { Layout, Surface } from "./adapters";
import type { Mark } from "./geometry";

type Reply = { id?: string; revision?: number; undo?: string; mark?: Mark };
type Review = { highlights: Mark[]; canEdit: boolean };
type Session = { serial: Promise<void>; history: string[]; saves: Map<string, number> };
const sessions = new Map<string, Session>();

// The editor and preview can mount together or swap independently.
// Their writes share one revision sequence and one undo stack.
function sessionFor(key: string) {
  const known = sessions.get(key);
  if (known) return known;
  const session: Session = { serial: Promise.resolve(), history: [], saves: new Map() };
  sessions.set(key, session);
  if (sessions.size > 32) sessions.delete(sessions.keys().next().value!);
  return session;
}

/** Every annotation command, including drawer actions, uses this queue.
 * A stale peer revision is never silently replaced by a fresh read. */
export function command(projectId: string, name: string, op: string, mark?: Mark, fields: object = {}) {
  const path = "/projects/" + encodeURIComponent(projectId) + "/highlights";
  const session = sessionFor(path + "/" + name);
  const { saves, history } = session;
  const work = session.serial.then(async () => {
    if (op === "undo" && !history.length) return;
    const local = mark && saves.get(mark.id);
    if (op === "takeSuggestion" && mark) {
      await request(path.replace(/highlights$/, "comments/") + mark.id + "/accept?revision=" + mark.revision, { method: "POST" });
      return { id: mark.id } as Reply;
    }
    const reply = await request<Reply>(path, json({
      op, document: name, id: mark?.id, revision: Math.max(local ?? 0, mark?.revision ?? 0),
      undo: op === "undo" ? history.at(-1) : undefined, ...fields,
    }));
    if (op === "undo") { history.pop(); saves.clear(); }
    if (reply.undo) {
      history.push(reply.undo);
      if (history.length > 200) history.shift();
    }
    if (mark) {
      if (reply.revision) saves.set(mark.id, reply.revision);
      else saves.delete(mark.id);
    }
    return reply;
  });
  session.serial = work.then(() => {}, e => {
    if (op === "undo" && e instanceof ApiError && e.status === 409) history.pop();
    if (mark) saves.delete(mark.id);
  });
  return work;
}

/** A single ordered queue per reader keeps quick typing, deletion and undo
 * in the order they happened. Only advance revisions for this reader's saves. */
export function useReview(projectId: string, name: string, surface?: Surface) {
  const path = "/projects/" + encodeURIComponent(projectId) + "/highlights";
  const [review, setReview] = useState<Review>({ highlights: [], canEdit: false });
  const [layout, setLayout] = useState<Layout>();
  const [failure, setFailure] = useState("");
  const flight = useRef<Promise<Layout> | null>(null);
  const { history } = sessionFor(path + "/" + name);
  const sequence = useRef(0);
  const error = useCallback((e: unknown) => {
    if (e instanceof ApiError) {
      if (e.status === 403) setFailure(pick("当前项目为只读。", "This project is read-only."));
      else if (e.status === 409) setFailure(pick("框选或预览已更新，请重新操作。", "The selection or preview changed. Try again."));
      else setFailure(pick("无法定位所选内容，请重新编译后再试。", e.message));
    } else setFailure(e instanceof Error ? e.message : String(e));
  }, []);
  const prepare = useCallback(() => {
    if (!surface) throw new Error("No preview");
    if (!flight.current) {
      flight.current = request<Layout>(path + "/layout", json({ document: name, ...surface.payload }))
        .then(data => { setLayout(data); setFailure(""); return data; })
        .catch(e => { flight.current = null; throw e; });
    }
    return flight.current;
  }, [name, path, surface]);

  const refresh = useCallback(async () => {
    const n = ++sequence.current;
    const params = new URLSearchParams({ document: name });
    if (surface) params.set("version", surface.version);
    if (flight.current) params.set("layout", (await flight.current).key);
    const result = await request<Review>(path + "?" + params);
    if (n !== sequence.current) return;
    if (surface && result.highlights.length && !params.has("layout")) {
      setReview(result);
      // A source-only instruction is useful even for a document without
      // a printable locator. A drawing gesture can retry explicitly.
      const optional = result.highlights.every(mark => mark.ranges.every(r => r.optionalPreview));
      const data = await (optional ? prepare().catch(() => null) : prepare());
      if (!data || n !== sequence.current) return;
      params.set("layout", data.key);
      const mapped = await request<Review>(path + "?" + params);
      if (n === sequence.current) setReview(mapped);
    } else setReview(result);
  }, [name, path, prepare, surface]);

  const read = useCallback(async () => {
    try {
      await refresh();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && flight.current) {
        flight.current = null;
        setLayout(undefined);
        await refresh().catch(error);
      } else error(e);
    }
  }, [refresh, error]);

  useEffect(() => {
    read();
    window.addEventListener("texbang-highlights", read);
    window.addEventListener("focus", read);
    // A detached HTML reader subscribes only to the HTML build stream.
    const poll = surface?.paper && document.querySelector('[data-testid="page-window"]') ? window.setInterval(read, 3500) : 0;
    return () => {
      sequence.current++;
      window.removeEventListener("texbang-highlights", read);
      window.removeEventListener("focus", read);
      window.clearInterval(poll);
    };
  }, [read, surface]);

  const send = useCallback(async (op: string, mark?: Mark, fields: object = {}) => {
    try {
      const reply = await command(projectId, name, op, mark, fields);
      if (!reply) return;
      setFailure("");
      const committed = reply.mark;
      if (committed) {
        // The change event also refreshes peers. Do not wait for a second
        // round trip and never overwrite a newer collaborative revision.
        setReview(previous => {
          const items = previous.highlights;
          const prior = items.find(m => m.id === committed.id);
          if (prior && prior.revision >= committed.revision) return previous;
          return { ...previous, highlights: prior
            ? items.map(m => m.id === committed.id ? committed : m) : [...items, committed] };
        });
      } else await read();
      return reply;
    } catch (e) {
      error(e);
      void read();
    }
  }, [projectId, name, read, error]);

  return { ...review, layout, prepare, read, send, failure, error, history };
}

export type ReviewActions = ReturnType<typeof useReview>;

/** Coordinate in-flight highlight create/resize requests with immediate Undo
 *  across both the preview layer and the source editor. */
export function usePendingCreate(send: ReviewActions["send"]) {
  const inflightRef = useRef(0);
  const seqRef = useRef(0);
  const pendingUndoRef = useRef(false);

  const begin = useCallback(() => {
    inflightRef.current += 1;
    return ++seqRef.current;
  }, []);

  const requestUndo = useCallback((): boolean => {
    if (inflightRef.current <= 0) return false;
    pendingUndoRef.current = true;
    return true;
  }, []);

  const settle = useCallback(
    async (token: number, reply: Reply | undefined): Promise<"undone" | "stale" | "committed"> => {
      if (token !== seqRef.current) return "stale";
      if (pendingUndoRef.current) {
        pendingUndoRef.current = false;
        if (reply?.id || reply?.undo) await send("undo");
        return "undone";
      }
      return reply?.id ? "committed" : "stale";
    },
    [send],
  );

  const finish = useCallback((token: number) => {
    inflightRef.current = Math.max(0, inflightRef.current - 1);
    if (token === seqRef.current) pendingUndoRef.current = false;
  }, []);

  const isWaiting = useCallback(() => inflightRef.current > 0, []);
  const isLatest = useCallback((token: number) => token === seqRef.current, []);

  return { begin, requestUndo, settle, finish, isWaiting, isLatest };
}
