import { useLocale, usePick } from "../i18n";
import { Button, IconButton } from "../ui/Button";
import { shellTheme } from "../ui/FloatingCard";
import { CloseIcon, CommentIcon } from "../ui/icons";
import { Tooltip } from "../ui/Tooltip";
import { useId, useLayoutEffect, useRef } from "react";

/** What to do with something you have selected.
 *
 *  A writer who has highlighted a paragraph has already said what they mean
 *  by pointing at it, so making them describe it again in a sentence is a
 *  tax. This is the row of verbs that removes it.
 *
 *  It seeds the composer rather than sending. Section 5 settled that rule
 *  for the `Fix` button on a diagnostic and gave the reason: the user always
 *  presses Enter on their own message. The argument is stronger here, not
 *  weaker, because rewording forty lines of a chapter is a larger act than
 *  fixing one error, and because the second half of the instruction is
 *  usually the part that matters: reword this, *and keep the citation*.
 *
 *  Deliberately not five verbs. There is no "Improve", which says nothing
 *  about what will change and produces the diff nobody can review, and no
 *  "Cite", because section 17's rule is that a citation is never composed
 *  and a verb that looks like it produces one is a promise this app does not
 *  make.
 */

type Verb = { id: string; label: string; prompt: string; hint: string };

/** The prompts are sentences rather than command words, so the writer can
 *  amend them in the box: the seeded text is a first draft of the question,
 *  not the question. */
function verbsFor(t: (zh: string, en: string) => string): Verb[] {
  return [
    {
      id: "reword",
      label: t("改写", "Reword"),
      prompt: t(
        "改写这段内容，保留原意、术语和所有引用：",
        "Reword this, keeping the meaning, the terminology and any citations:",
      ),
      hint: t("换一种表达方式，不改变原意", "Say it differently, without changing what it says"),
    },
    {
      id: "shorten",
      label: t("精简", "Shorten"),
      prompt: t(
        "精简这段内容，不要遗漏任何论断或数据：",
        "Tighten this without losing any claim or number it makes:",
      ),
      hint: t("用更少的字表达相同的内容", "Fewer words, same content"),
    },
    {
      id: "expand",
      label: t("扩写", "Expand"),
      prompt: t(
        "扩写这段内容，保持与上下文一致的语调和引用密度：",
        "Expand this, staying in the surrounding voice and citation density:",
      ),
      hint: t("进一步展开阐述", "Develop the idea further"),
    },
    {
      id: "ask",
      label: t("提问", "Ask"),
      prompt: t("关于这段内容：", "About this:"),
      hint: t("就这段内容提问，而不是修改它", "Ask something about it rather than changing it"),
    },
  ];
}

export default function SelectionActions({
  lines,
  at,
  onPick,
  onDismiss,
  onMeasure,
  verbs = true,
  onComment,
}: {
  /** Which lines are selected, for the label. Inclusive and 1-based. */
  lines: { from: number; to: number };
  /** Where to draw it, in pixels within the editor pane. */
  at: { left: number; top: number };
  onPick: (prompt: string) => void;
  onDismiss: () => void;
  /** The row's real size once it is drawn, so the pane can place it
   *  clear of the text rather than by a guess. */
  onMeasure?: (size: { width: number; height: number }) => void;
  /** Whether the agent's four verbs are offered: not for a selection too
   *  short to ask anything about, which still gets Comment. */
  verbs?: boolean;
  /** Start a comment on the selection. After a rule, apart from the
   *  verbs, because it does not talk to the agent. */
  onComment?: () => void;
}) {
  const locale = useLocale();
  const t = usePick();
  const tip = useId();
  const box = useRef<HTMLDivElement | null>(null);
  useLayoutEffect(() => {
    const element = box.current;
    if (!element || !onMeasure) return;
    // A mouse drag can grow from just Add comment to the full toolbar
    // without changing line numbers. Re-measure when its contents wrap.
    const measure = () => onMeasure({ width: element.offsetWidth, height: element.offsetHeight });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [onMeasure, lines.from, lines.to, locale, verbs]);
  const span =
    lines.from === lines.to
      ? t(`第 ${lines.from} 行`, `Line ${lines.from}`)
      : t(`第 ${lines.from} 至 ${lines.to} 行`, `Lines ${lines.from} to ${lines.to}`);
  const items = verbs ? verbsFor(t) : [];
  return (
    <div
      ref={box}
      role="group"
      aria-label={t(`已选中${span}`, `${span} selected`)}
      data-testid="selection-actions"
      // 5px radius, because this is a card rather than a row, and the one
      // shadow the design allows a floating surface. Furniture, like the
      // spelling menu beside it: the two things that float over the page
      // used to follow the page, and on a white page that made them a
      // pale card one step from the paper. See section 32.
      // The kit's card, in the shell's palette: the two things that float
      // over the page used to follow the page, and on a white page that
      // made them a pale card one step from the paper.  See section 32.
      className={`nx-card nx-arrive absolute z-20 flex items-center gap-0.5 !px-1.5 !py-1 ${shellTheme()}`}
      style={{ left: at.left, top: at.top }}
      onMouseDown={(event) => {
        // The selection is the whole point of this control, and a press
        // inside it would collapse it before the click landed.
        event.preventDefault();
      }}
    >
      <span className="t-meta px-1 pr-2 tabular-nums text-ink-3">{span}</span>
      {items.map((verb) => (
        <Button
          key={verb.id}
          size="inline"
          className="!text-ink"
          data-testid={`selection-${verb.id}`}
          title={verb.hint}
          onClick={() => onPick(verb.prompt)}
        >
          {verb.label}
        </Button>
      ))}
      {onComment ? (
        <>
          {verbs ? <span className="nx-selection-rule" aria-hidden="true" /> : null}
          <Button
            size="inline"
            className="!text-ink"
            icon={<CommentIcon size={13} />}
            data-testid="selection-comment"
            aria-describedby={tip}
            onClick={onComment}
          >
            {t("添加批注", "Add comment")}
            <Tooltip id={tip}>{t("对此处添加批注 (Ctrl+Alt+M)", "Leave a comment on this (Ctrl+Alt+M)")}</Tooltip>
          </Button>
        </>
      ) : null}
      <IconButton
        label={t("收起", "Put this away")}
        data-testid="selection-dismiss"
        className="!h-6 !w-6"
        onClick={onDismiss}
      >
        <CloseIcon size={12} />
      </IconButton>
    </div>
  );
}
