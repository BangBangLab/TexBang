import { useEffect, useMemo, useRef, useState } from "react";
import { usePick } from "../i18n";
import { headingAt, type Heading } from "../outline";
import { get, set, useStore } from "../store";
import { Chevron } from "../chrome";
import api from "../api";
import { limitable, limitLabel, limitSpan } from "../words";
import { Button } from "../ui/Button";
import { Empty, Input, Pressable } from "../ui/controls";

/** Past the last line of any file: the last section's limit is counted to
 *  the end of the file, and asking for the line count here would recount
 *  on every newline typed. The server takes the lines that exist. */
const TO_THE_END = 1_000_000;

/** The indent step, matching the file tree above it: the width of a Source
 *  Sans lowercase n at 13px, so the two lists sit on one grid. */
/** Sixteen pixels a level, as the page draws the drawer's indents. */
const INDENT = 16;

/** The table of contents for the file in the editor.
 *
 *  It lists what the source says rather than what the last build produced,
 *  so a section shows up in the rail the moment it is typed rather than one
 *  compile later.  In a skeleton document like main.tex the `\include`
 *  lines are the outline, so those are listed too and open the file they
 *  name -- which makes this the chapter list for the whole dissertation
 *  when main.tex is in front, and the section list for a chapter when the
 *  chapter is. */
export default function SectionsPanel({
  open = false,
  onToggle,
  onJump,
  grow,
  /** How an included path is resolved, so a row can say whether the file
   *  it names is actually there. */
  resolve,
  drawer = false,
}: {
  open?: boolean;
  onToggle?: () => void;
  onJump: (heading: Heading) => void;
  /** True when the file list is folded away and there is room to spare. */
  grow: boolean;
  resolve: (path: string) => string | undefined;
  /** Inside the activity bar's drawer, which draws the heading row and
   *  holds one instrument at a time: the panel's own header is not drawn
   *  and its body is always open. */
  drawer?: boolean;
}) {
  const t = usePick();
  const headings = useStore((s) => s.outline);
  const line = useStore((s) => s.cursor.line);
  const activePath = useStore((s) => s.activePath);
  const tree = useStore((s) => s.tree);
  const viewing = useStore((s) => s.viewing);
  const projectId = useStore((s) => s.projectId);
  const limits = useStore((s) => s.settings.wordLimits);
  const builtAt = useStore((s) => s.pdfStamp);
  // The row whose limit is being typed, by its line, and what is typed.
  const [editing, setEditing] = useState<number | null>(null);
  const [draft, setDraft] = useState("");
  // Counted words for each limited row, by its title; a row whose count
  // has not come back yet shows a dash.
  const [counts, setCounts] = useState<Record<string, number | null>>({});
  // A roving tabindex, as in the file tree beside it: the list is one tab
  // stop and the arrow keys move within it.  A chapter file has forty
  // headings, and forty tab stops between the tree and the trash is not a
  // keyboard path anybody would use twice.
  const [focused, setFocused] = useState(0);
  // Clamped, and reset when the file changes. It is an index into
  // `headings`, and the list is rebuilt whenever the editor opens
  // something else: a heading number from a long chapter left a
  // three-heading file with no row carrying the tab stop at all, so the
  // rail could not be reached with Tab until somebody clicked it. The same
  // fault as the file tree's, in the panel underneath it.
  const stop = headings.length ? Math.min(focused, headings.length - 1) : 0;
  useEffect(() => setFocused(0), [activePath]);
  useEffect(() => setEditing(null), [activePath]);
  const list = useRef<HTMLDivElement | null>(null);

  // Only rows with a limit are counted, by the counter the strip uses, and
  // again after each build, which is when the strip counts too. A file
  // with no limits asks for nothing.
  const limited = useMemo(
    () => headings
      .map((heading, index) => ({ heading, index }))
      .filter(({ heading }) => limitable(heading) && limits[heading.title]),
    [headings, limits],
  );
  useEffect(() => {
    if (!projectId || !activePath || viewing || !limited.length) {
      setCounts({});
      return;
    }
    let cancelled = false;
    void Promise.all(
      limited.map(async ({ heading, index }) => {
        const span = limitSpan(headings, index, TO_THE_END);
        try {
          const result = await api.words(projectId, activePath, "section", span);
          return [heading.title, result.words] as const;
        } catch {
          return [heading.title, null] as const;
        }
      }),
    ).then((found) => {
      if (!cancelled) setCounts(Object.fromEntries(found));
    });
    return () => {
      cancelled = true;
    };
  }, [projectId, activePath, viewing, limited, headings, builtAt]);

  // The whole table goes to the project, which keeps it in nexttex.toml
  // and tells every window; this one takes it at once rather than after
  // the round trip.
  const keepLimit = (title: string, raw: string) => {
    setEditing(null);
    const words = Number.parseInt(raw.replace(/[^0-9]/g, ""), 10);
    const next = { ...limits };
    if (Number.isFinite(words) && words > 0) next[title] = Math.min(words, 100_000);
    else delete next[title];
    if (JSON.stringify(next) === JSON.stringify(limits) || !projectId) return;
    const settings = get().settings;
    set({ settings: { ...settings, wordLimits: next } });
    void api.setProjectSettings(projectId, { wordLimits: next }).catch(() => {
      set({ settings: { ...get().settings, wordLimits: limits } });
    });
  };

  // Where the caret is, which is what makes this navigation rather than a
  // list: the section being written is the one shown as current.
  const here = useMemo(() => headingAt(headings, line), [headings, line]);
  // A chapter file has no \chapter in it, so its sections would otherwise
  // sit indented against a left edge nothing occupies.
  const base = useMemo(
    () => (headings.length ? Math.min(...headings.map((h) => h.level)) : 0),
    [headings],
  );
  // The badge earns its place only when it distinguishes something.  On a
  // skeleton document every row is a file, and the word repeated down the
  // whole rail says nothing.
  const mixed = useMemo(
    () => headings.some((h) => h.path) && headings.some((h) => !h.path),
    [headings],
  );
  // An \include for a chapter not yet written is the normal state of a
  // skeleton document.  Saying so is more useful than a row that looks
  // live and does nothing -- and it names the compile error coming next.
  const missing = useMemo(() => {
    const gone = new Set<string>();
    if (!tree) return gone;
    for (const heading of headings) {
      if (heading.path && !resolve(heading.path)) gone.add(heading.path);
    }
    return gone;
  }, [headings, tree, resolve]);

  const moveFocus = (index: number) => {
    const clamped = Math.max(0, Math.min(index, headings.length - 1));
    setFocused(clamped);
    const rows = list.current?.querySelectorAll<HTMLElement>("[data-testid='section-row']");
    rows?.[clamped]?.focus();
  };

  const shown = drawer || open;
  return (
    <div
      className={`${drawer ? "" : "border-t border-line "}${
        shown && grow
          ? "flex min-h-26 flex-1 flex-col overflow-hidden"
          : "shrink-0"
      }`}
      data-testid="sections-panel"
    >
      {drawer ? null : (
        <Pressable
          className="flex h-6.5 w-full shrink-0 items-center justify-between px-2.5 transition-colors duration-[var(--dur-quick)] hover:bg-surface-2"
          aria-expanded={open}
          data-testid="sections-toggle"
          onClick={onToggle}
        >
          <span className="t-micro text-ink-2">{t("章节", "Sections")}</span>
          <span className="flex items-center gap-2">
            {headings.length ? (
              <span className="t-micro text-ink-3">{headings.length}</span>
            ) : null}
            <span className={`text-ink-3 ${open ? "rotate-180" : ""}`}>
              <Chevron direction="down" />
            </span>
          </span>
        </Pressable>
      )}
      {shown ? (
        <div
          ref={list}
          className={`flex flex-col px-2 py-1 ${
            grow ? "min-h-0 flex-1 overflow-auto" : "max-h-60 overflow-auto"
          }`}
        >
          {!activePath ? (
            <Empty>{t("打开文件即可查看章节结构。", "Open a file to see its sections.")}</Empty>
          ) : !headings.length ? (
            <Empty>{t("当前文件尚无章节标题。", "No sections in this file yet.")}</Empty>
          ) : (
            headings.map((heading, index) => {
              const current = index === here && !heading.path;
              const gone = heading.path ? missing.has(heading.path) : false;
              const weight =
                heading.kind === "chapter" || heading.kind === "part"
                  ? "font-medium"
                  : "";
              return (
                // The kit's row, as the page draws the drawer: 30 px, the
                // wash under the pointer and the chosen one, 16 px per
                // level, the pen dot on the heading under the caret, and a
                // heading whose file is not in the project yet greyed with
                // the reason as its tail. The row is a plain element with
                // a button for its own act, the jump, and the limit's
                // control beside it, so neither is inside the other.
                <div
                  key={`${heading.line}:${heading.title}`}
                  className={`nx-row nx-section-row shrink-0 ${gone ? "!text-ink-3 hover:!bg-transparent" : ""}`}
                  data-selected={current || undefined}
                  style={{ paddingLeft: 8 + (heading.level - base) * INDENT }}
                >
                  <Pressable
                    data-testid="section-row"
                    aria-current={current ? "true" : undefined}
                    data-line={heading.line}
                    data-kind={heading.kind}
                    disabled={gone}
                    tabIndex={index === stop ? 0 : -1}
                    className={`nx-section-jump ${gone ? "cursor-default" : ""}`}
                    title={
                      heading.path
                        ? gone
                          ? t(`${heading.path} 尚未加入本项目`, `${heading.path} is not in this project yet`)
                          : t(`打开 ${heading.path}`, `Open ${heading.path}`)
                        : t(`${heading.title}，第 ${heading.line} 行`, `${heading.title}, line ${heading.line}`)
                    }
                    onFocus={() => setFocused(index)}
                    onClick={() => onJump(heading)}
                    onKeyDown={(event) => {
                      if (event.key === "ArrowDown") {
                        event.preventDefault();
                        moveFocus(index + 1);
                      } else if (event.key === "ArrowUp") {
                        event.preventDefault();
                        moveFocus(index - 1);
                      } else if (event.key === "Home") {
                        event.preventDefault();
                        moveFocus(0);
                      } else if (event.key === "End") {
                        event.preventDefault();
                        moveFocus(headings.length - 1);
                      }
                    }}
                  >
                    {/* A dot rather than a rule or a fill: the mark moves as
                        the writer types, and anything that changed a row's
                        size would shift every row below it several times a
                        minute.  A fill would also take the row's own hover. */}
                    <span
                      className={`h-1.25 w-1.25 shrink-0 rounded-full ${
                        current ? "bg-pen" : "bg-transparent"
                      }`}
                    />
                    <span className={`nx-row-label ${weight}`}>{heading.title}</span>
                    {gone ? (
                      <span className="nx-row-trailing nx-row-trailing-always">{t("尚未在项目中", "not in the project yet")}</span>
                    ) : mixed && heading.path ? (
                      <span className="nx-row-trailing nx-row-trailing-always">{t("文件", "file")}</span>
                    ) : null}
                  </Pressable>
                  {gone || !limitable(heading) || viewing ? null : editing === heading.line ? (
                    <span className="nx-limit-edit">
                      <Input
                        autoFocus
                        inputMode="numeric"
                        aria-label={t(`${heading.title} 的字数上限`, `Word limit for ${heading.title}`)}
                        data-testid="section-limit-field"
                        className="nx-limit-field"
                        value={draft}
                        placeholder={t("无", "none")}
                        onChange={(event) => setDraft(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") {
                            event.preventDefault();
                            keepLimit(heading.title, draft);
                          } else if (event.key === "Escape") {
                            event.preventDefault();
                            event.stopPropagation();
                            setEditing(null);
                          }
                        }}
                        onBlur={() => editing === heading.line && keepLimit(heading.title, draft)}
                      />
                      {t("字", "words")}
                    </span>
                  ) : limits[heading.title] ? (
                    <Pressable
                      data-testid="section-limit"
                      tabIndex={index === stop ? 0 : -1}
                      data-over={(counts[heading.title] ?? 0) > limits[heading.title] || undefined}
                      className="nx-limit-count"
                      title={t(
                        `上限 ${limits[heading.title].toLocaleString()} 字，点击修改。`,
                        `A limit of ${limits[heading.title].toLocaleString()} words. Press to change it.`,
                      )}
                      onClick={() => {
                        setDraft(String(limits[heading.title]));
                        setEditing(heading.line);
                      }}
                    >
                      {t(
                        counts[heading.title] == null
                          ? `- / ${limits[heading.title].toLocaleString()}`
                          : `${counts[heading.title]!.toLocaleString()} / ${limits[heading.title].toLocaleString()}`,
                        limitLabel(counts[heading.title] ?? null, limits[heading.title]),
                      )}
                    </Pressable>
                  ) : (
                    <span className="nx-row-trailing">
                      {/* Reached by Tab from its own row only: the list stays
                          one stop, and the row being walked offers its
                          limit as the next. */}
                      <Button
                        size="inline"
                        tabIndex={index === stop ? 0 : -1}
                        data-testid="section-limit-set"
                        title={t(`为 ${heading.title} 设置字数上限`, `Set a word limit for ${heading.title}`)}
                        onClick={() => {
                          setDraft("");
                          setEditing(heading.line);
                        }}
                      >
                        {t("上限", "Limit")}
                      </Button>
                    </span>
                  )}
                </div>
              );
            })
          )}
          {viewing ? (
            <p className="nx-note">
              {t(
                "当前显示的是历史版本的章节。点击任意标题将返回当前文件。",
                "Sections of the old version. Clicking one returns to the live file.",
              )}
            </p>
          ) : null}
          {activePath && headings.length ? (
            <p className="nx-note mt-auto pt-3">{t("点击标题即可跳转。", "Click a heading to go there.")}</p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

