import { useLayoutEffect, useMemo } from "react";
import type { HtmlBookmark } from "./html-place";

// A window owns its own reading positions. Keep recent papers, including
// closed tabs, without retaining every paragraph visited in a long session.
const RECENT_PAPERS = 32;

export function useHtmlBookmark(projectId: string | null, path: string): HtmlBookmark {
  const recent = useMemo(() => new Map<string, HtmlBookmark>(), [projectId]);
  const bookmark = useMemo(() => recent.get(path) ?? {}, [recent, path]);
  useLayoutEffect(() => {
    if (!projectId || !path) return;
    recent.delete(path);
    recent.set(path, bookmark);
    if (recent.size > RECENT_PAPERS) recent.delete(recent.keys().next().value!);
  }, [recent, path, projectId, bookmark]);
  return bookmark;
}
