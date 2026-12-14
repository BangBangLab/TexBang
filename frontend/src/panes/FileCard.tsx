import { useEffect, useMemo, useRef, useState } from "react";
import type { TreeNode } from "../api";
import { usePick } from "../i18n";
import { useOnScreen, type Wanted } from "../place-menu";
import { useStore } from "../store";
import { sizeOf } from "../size";
import { FloatingCard } from "../ui/FloatingCard";
import { toShell } from "../viewport";
import { thumbnail, type Thumbnail } from "./thumbnails";

/** The card that opens beside a tree row for a file the editor cannot
 *  edit: a thumbnail, the file's name, and one line with its pixel size,
 *  its byte size and its folder, as the direction page draws it.
 *
 *  Fixed rather than absolute, because the tree scrolls and a card inside
 *  a scrolling box is clipped at its edge; placed under the row's left
 *  edge and moved above it when there is no room beneath. It takes no
 *  pointer events, since it has no controls and must never sit between
 *  the pointer and the row it describes. Loaded only when a hover has
 *  armed, so the tree, which is in the entry chunk, carries none of it.
 */

const WIDTH = 232;
const GAP = 2;

export default function FileCard({
  node,
  anchor,
}: {
  node: TreeNode;
  /** The row's box, in viewport pixels. */
  anchor: { left: number; top: number; bottom: number; width: number };
}) {
  const t = usePick();
  const projectId = useStore((s) => s.projectId);
  const [thumb, setThumb] = useState<Thumbnail | null>(null);
  const el = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let live = true;
    setThumb(null);
    if (projectId) {
      void thumbnail(projectId, node.path, node.mtime ?? node.size ?? 0, node.size).then((made) => {
        if (live) setThumb(made);
      });
    }
    return () => {
      live = false;
    };
  }, [projectId, node.path, node.mtime, node.size]);

  const wanted = useMemo<Wanted>(
    () => ({
      left: toShell(anchor.left) + 48,
      top: toShell(anchor.bottom) + GAP,
      flip: toShell(anchor.top) - GAP,
    }),
    [anchor.left, anchor.bottom, anchor.top],
  );
  const placed = useOnScreen(el, wanted, thumb) ?? wanted;

  const folder = node.path.includes("/") ? node.path.slice(0, node.path.lastIndexOf("/")) : "";
  const facts = [
    thumb && thumb.width ? `${thumb.width} × ${thumb.height}${thumb.unit === "pt" ? " pt" : ""}` : "",
    node.size !== undefined ? sizeOf(node.size) : "",
    folder ? t(`位于 ${folder}`, `in ${folder}`) : t("位于根目录", "at the root"),
  ].filter(Boolean);

  return (
    <FloatingCard
      ref={el}
      testid="file-card"
      className="pointer-events-none fixed z-40 p-[10px_12px]"
      style={{
        left: placed.left,
        top: placed.top,
        width: Math.min(WIDTH, Math.max(160, toShell(anchor.width) - 56)),
      }}
      role="tooltip"
    >
      {thumb?.url ? (
        <div className="nx-thumb">
          <img src={thumb.url} alt="" />
        </div>
      ) : null}
      <p className="text-compact leading-4.5 font-medium text-ink">{node.name}</p>
      <p className="t-meta text-ink-3">{facts.join(t("，", ", "))}</p>
    </FloatingCard>
  );
}
