import { useEffect, useState } from "react";
import api from "../api";
import { currentLocale, pick, usePick } from "../i18n";
import { refreshTrash, set, useStore } from "../store";
import { Button } from "../ui/Button";
import { Empty, Row } from "../ui/controls";
import { Menu, MenuDivider, MenuItem } from "../ui/Menu";
import { atPointer, claimsRightClick, type Wanted } from "../place-menu";
import { FileIcon, ImageIcon } from "../ui/icons";
import { kindOf } from "./file-kinds";

/** What has been deleted, and how to get it back.
 *
 *  Nothing here is ever cleaned up on a timer: a trash that empties itself
 *  is a trash that loses the thing you went looking for.  It is the
 *  activity bar's Deleted drawer, and it never hides itself: empty, it is
 *  one sentence, as the direction page draws it. */
export default function TrashPanel({ onRefresh }: { onRefresh: () => void }) {
  const t = usePick();
  const entries = useStore((s) => s.trash);
  const failed = useStore((s) => s.trashFailed);
  const projectId = useStore((s) => s.projectId);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [busy, setBusy] = useState("");
  /** A row's right-click menu: which entry, and where. */
  const [menu, setMenu] = useState<{ id: string; at: Wanted } | null>(null);
  // The store's list starts empty and is filled by the first answer;
  // until it has come, an empty list means nothing is known yet, not that
  // nothing is deleted, so no empty state is drawn before it.
  const [known, setKnown] = useState(false);

  useEffect(() => {
    if (projectId) void refreshTrash(projectId).then(() => setKnown(true));
  }, [projectId]);

  const act = async (what: "restore" | "purge" | "empty", id = "") => {
    if (!projectId) return;
    setBusy(id || what);
    try {
      if (what === "restore") {
        const result = await api.restoreTrash(projectId, id);
        if (result.renamed) {
          set({
            error: t(
              `原路径已有同名文件，已恢复为 ${result.renamed}。`,
              `Something was already at that path, so it came back as ${result.renamed}.`,
            ),
          });
        }
      } else if (what === "purge") {
        await api.purgeTrash(projectId, id);
      } else {
        await api.emptyTrash(projectId);
      }
      await refreshTrash(projectId);
      onRefresh();
    } catch (error: any) {
      set({ error: error.message });
    } finally {
      setBusy("");
      setConfirming(null);
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col px-2 pb-1" data-testid="trash-panel">
      {!entries.length && !known ? null : !entries.length && failed ? (
        <Empty data-testid="trash-unavailable">{t("无法读取回收站。", "Could not read the trash.")}</Empty>
      ) : !entries.length ? (
        <Empty>
          {t(
            "没有已删除的文件。移入回收站的文件及其历史记录会保留在此，直到你手动清空。",
            "Nothing deleted. A file you move to the trash waits here, with its history, until you empty it.",
          )}
        </Empty>
      ) : (
        <div className="min-h-0 flex-1 overflow-auto">
          {entries.map((entry) => {
            const [stem, extension] = splitName(entry.name);
            const image = kindOf(entry.name) === "image";
            return (
              // The kit's row: the file's mark, the name with its extension
              // in the third ink, and at the right the time at rest,
              // giving way to Restore and Delete under the pointer; the
              // "for good" question takes the row's tail when asked.
              <Row
                key={entry.id}
                data-testid="trash-entry"
                data-path={entry.path}
                title={entry.path}
                onContextMenu={(event) => {
                  // The row's Restore and Delete at the pointer; a button
                  // keeps its own right-click.
                  if (!claimsRightClick(event)) return;
                  if ((event.target as HTMLElement).closest("button")) return;
                  event.preventDefault();
                  setMenu({ id: entry.id, at: atPointer(event, event.currentTarget, 200) });
                }}
                leading={image ? <ImageIcon /> : <FileIcon />}
                note={entry.source ? whyItWent(entry.why) : undefined}
                trailingAlways
                trailing={
                  <span className="nx-row-tail">
                    <span className="nx-row-when tabular-nums">{when(entry.at)}</span>
                    <span className="nx-row-actions flex items-center gap-0.5" data-always={confirming === entry.id || undefined}>
                      {confirming === entry.id ? (
                        <>
                          <span className="pr-1 text-ink-2">{t("永久删除？", "For good?")}</span>
                          <Button size="inline" variant="danger" onClick={() => act("purge", entry.id)}>
                            {t("删除", "Delete")}
                          </Button>
                          <Button size="inline" onClick={() => setConfirming(null)}>
                            {t("保留", "Keep")}
                          </Button>
                        </>
                      ) : (
                        <>
                          <Button
                            size="inline"
                            disabled={busy === entry.id}
                            onClick={() => act("restore", entry.id)}
                          >
                            {busy === entry.id ? t("正在恢复", "Restoring") : t("恢复", "Restore")}
                          </Button>
                          <Button size="inline" variant="danger" onClick={() => setConfirming(entry.id)}>
                            {t("删除", "Delete")}
                          </Button>
                        </>
                      )}
                    </span>
                  </span>
                }
              >
                <span className="text-ink">{stem}</span>
                <span className="text-ink-3">{extension}</span>
              </Row>
            );
          })}
        </div>
      )}
      {menu && entries.some((entry) => entry.id === menu.id) ? (
        <Menu open wanted={menu.at} onClose={() => setMenu(null)} label={t("已删除文件", "Deleted file")} testid="trash-row-menu" width={200}>
          <MenuItem
            disabled={busy === menu.id}
            onClick={() => {
              setMenu(null);
              void act("restore", menu.id);
            }}
          >
            {t("恢复", "Restore")}
          </MenuItem>
          <MenuDivider />
          {/* Asks on the row, For good?, as the row's own Delete does. */}
          <MenuItem
            danger
            onClick={() => {
              setMenu(null);
              setConfirming(menu.id);
            }}
          >
            {t("删除…", "Delete…")}
          </MenuItem>
        </Menu>
      ) : null}
      {entries.length ? (
        <div className="nx-panel-foot">
          {confirming === "all" ? (
            <>
              <span className="t-meta flex-1 text-ink-2">
                {t(
                  `永久删除全部 ${entries.length} 项及其历史记录？`,
                  `Delete all ${entries.length} for good, with their history?`,
                )}
              </span>
              <Button size="inline" variant="danger" onClick={() => act("empty")}>
                {t("清空", "Empty")}
              </Button>
              <Button size="inline" onClick={() => setConfirming(null)}>
                {t("保留", "Keep")}
              </Button>
            </>
          ) : (
            <Button size="inline" onClick={() => setConfirming("all")}>
              {t("清空回收站", "Empty the trash")}
            </Button>
          )}
        </div>
      ) : null}
    </div>
  );
}

/** The same clock the history panel uses: two panels answering "when did
 *  this happen to this file" should not answer it two different ways. */
function when(at: number): string {
  const date = new Date(at);
  const locale = currentLocale();
  if (date.toDateString() === new Date().toDateString()) {
    return date.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
  }
  return date.toLocaleDateString(locale, { day: "numeric", month: "short" });
}

function splitName(name: string): [string, string] {
  const dot = name.lastIndexOf(".");
  if (dot <= 0) return [name, ""];
  return [name.slice(0, dot), name.slice(dot)];
}

/** What put a file here, when it was not the writer: the entry's own
 *  sentence with a capital. The sync that carries a collaborator's
 *  deletion does not say which collaborator, so the sentence does not
 *  name one. */
export function whyItWent(why: string | undefined): string {
  const said = (why ?? "").trim() || pick("并非由你删除", "Not deleted by you");
  return said.charAt(0).toUpperCase() + said.slice(1);
}
