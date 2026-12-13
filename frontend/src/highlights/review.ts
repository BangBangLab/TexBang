import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, json, request } from "../http";
import { pick } from "../i18n";
import type { Layout, Surface } from "./adapters";
import type { Mark } from "./geometry";

type Reply = { id?: string; revision?: number; undo?: string; mark?: Mark };
type Review = { highlights: Mark[]; canEdit: boolean };
const undoStacks = new Map<string, string[]>();

/** A single ordered queue per reader keeps quick typing, deletion and undo
 * in the order they happened. Only advance revisions for this reader's saves. */
export function useReview(projectId: string, name: string, surface: Surface) {
  const path = "/projects/" + encodeURIComponent(projectId) + "/highlights";
  const [review, setReview] = useState<Review>({ highlights: [], canEdit: false });
  const [layout, setLayout] = useState<Layout>();
  const [failure, setFailure] = useState("");
  const flight = useRef<Promise<Layout> | null>(null);
  const serial = useRef(Promise.resolve());
  const sequence = useRef(0);
  const saves = useRef(new Map<string, number>());
  const stackId = path + "/" + name;
  const history = useRef(undoStacks.get(stackId) ?? []).current;
  const error = useCallback((e: unknown) => {
    if (e instanceof ApiError) {
      if (e.status === 403) setFailure(pick("当前项目为只读。", "This project is read-only."));
      else if (e.status === 409) setFailure(pick("框选或预览已更新，请重新操作。", "The selection or preview changed. Try again."));
      else setFailure(pick("无法定位所选内容，请重新编译后再试。", e.message));
    } else setFailure(e instanceof Error ? e.message : String(e));
  }, []);
  const prepare = useCallback(() => {
    if (!flight.current) {
      flight.current = request<Layout>(path + "/layout", json({ document: name, ...surface.payload }))
        .then(data => { setLayout(data); setFailure(""); return data; })
        .catch(e => { flight.current = null; throw e; });
    }
    return flight.current;
  }, [name, path, surface]);

  const refresh = useCallback(async () => {
    const n = ++sequence.current;
    const params = new URLSearchParams({ document: name, version: surface.version });
    if (flight.current) params.set("layout", (await flight.current).key);
    const result = await request<Review>(path + "?" + params);
    if (n !== sequence.current) return;
    if (result.highlights.length && !params.has("layout")) {
      setReview(result);
      const data = await prepare();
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
    undoStacks.set(stackId, history);
    if (undoStacks.size > 32) undoStacks.delete(undoStacks.keys().next().value!);
    read();
    window.addEventListener("texbang-highlights", read);
    window.addEventListener("focus", read);
    // A detached HTML reader subscribes only to the HTML build stream.
    const poll = surface.paper && document.querySelector('[data-testid="page-window"]') ? window.setInterval(read, 3500) : 0;
    return () => {
      sequence.current++;
      window.removeEventListener("texbang-highlights", read);
      window.removeEventListener("focus", read);
      window.clearInterval(poll);
    };
  }, [read, surface, stackId, history]);

  const send = useCallback((op: string, mark?: Mark, fields: object = {}) => {
    const work = serial.current.then(async () => {
      if (op === "undo" && !history.length) return;
      const local = mark && saves.current.get(mark.id);
      const reply = await request<Reply>(path, json({
        op, document: name, id: mark?.id, revision: Math.max(local ?? 0, mark?.revision ?? 0),
        undo: op === "undo" ? history.at(-1) : undefined, ...fields,
      }));
      if (op === "undo") { history.pop(); saves.current.clear(); }
      if (reply.undo) {
        history.push(reply.undo);
        if (history.length > 200) history.shift();
      }
      if (mark) {
        if (reply.revision) saves.current.set(mark.id, reply.revision);
        else saves.current.delete(mark.id);
      }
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
    });
    serial.current = work.then(() => {}, e => {
      if (op === "undo" && e instanceof ApiError && e.status === 409) history.pop();
      if (mark) saves.current.delete(mark.id);
      error(e);
      void read();
    });
    return work.catch(() => undefined);
  }, [history, name, path, read, error]);

  return { ...review, layout, prepare, send, failure, error, history };
}
