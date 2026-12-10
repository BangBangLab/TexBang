import { useEffect, useRef, useState } from "react";
import { usePick } from "../../i18n";
import { useDismiss } from "../../useDismiss";
import { useOnScreen, type Wanted } from "../../place-menu";
import { toShell } from "../../viewport";

/** What everything on the projects screen does.
 *
 *  A popover rather than a sheet, and much shorter than the in-project
 *  tutorial, because everything it describes is on the screen behind it.
 *  It carries no figures for the same reason: a picture of something the
 *  reader is already looking at is the least informative figure there is. */
export default function ScreenGuide({
  anchor,
  onClose,
}: {
  anchor: React.RefObject<HTMLButtonElement | null>;
  onClose: () => void;
}) {
  const t = usePick();
  const card = useRef<HTMLDivElement | null>(null);
  useDismiss(card, true, onClose, anchor);

  useEffect(() => {
    card.current?.focus();
  }, []);

  // Fixed and placed by `placeMenu`, the file menu's road, rather than
  // absolute under its button: the button stands at the foot of the
  // projects rail now, where "under" is below the window, and inside a
  // column that scrolls.  Right edges aligned when there is room, above
  // the button when there is none below, pushed in from the left on a
  // phone.  Read once, in shell pixels; the card does not follow a resize
  // and nobody resizes a window with a help card open.
  const [wanted] = useState<Wanted>(() => {
    const box = anchor.current?.getBoundingClientRect();
    if (!box) return { left: 120, top: 120 };
    return {
      left: toShell(box.right) - WIDTH,
      top: toShell(box.bottom) + 4,
      flip: toShell(box.top) - 4,
    };
  });
  const placed = useOnScreen(card, wanted) ?? wanted;

  const rows = rowsFor(t);

  return (
    <div
      ref={card}
      role="dialog"
      aria-labelledby="screen-guide-heading"
      data-testid="screen-guide"
      tabIndex={-1}
      className="nx-arrive nx-card nx-guide fixed z-40 max-h-[calc(100vh-16px)] w-80 overflow-auto outline-none"
      style={{ left: placed.left, top: placed.top }}
    >
      <div
        id="screen-guide-heading"
        className="nx-guide-title"
      >
        {t("关于此页面", "This screen")}
      </div>
      {rows.map(([key, label, line]) => (
        <div key={key} className="nx-guide-row">
          <div className="nx-guide-label">{label}</div>
          <p className="nx-guide-line">{line}</p>
        </div>
      ))}
      <div className="nx-guide-foot">
        <p className="t-micro text-ink-3">
          {t(
            "磁盘上的项目始终保持为普通的 LaTeX 项目。TexBang 添加的所有数据都存放在文件旁的 ",
            "A project on disk stays an ordinary LaTeX project. Everything TexBang adds lives in a ",
          )}
          <code className="t-code-sm">.nexttex/</code>
          {t(" 目录中。", " folder beside your files.")}
        </p>
      </div>
    </div>
  );
}

/** The card's width, which `wanted` needs before the card is measured. */
const WIDTH = 320;

function rowsFor(t: (zh: string, en: string) => string): [string, string, string][] {
  return [
    [
      "open",
      t("点击项目即可打开", "Click a project to open it"),
      t("点击项目行的任意位置即可打开，打开时会自动开始编译排版。", "Anywhere in the row. It typesets as it opens."),
    ],
    [
      "new",
      t("新建项目", "New project"),
      t(
        "输入名称、选择保存位置，并挑选起始模板（论文、报告、演讲稿、信件或求职材料）。如需导入已有文件夹、接受他人邀请、上传压缩包，或通过 arXiv ID 或 Git 链接导入，请点击「从外部导入」。",
        "A name, where to put it, and what to start from: an article, a report, a talk, a letter or a job application. The other ways in, a folder you already have, an invite somebody sent, a zip or an arXiv id or a git URL, are behind Other ways in.",
      ),
    ],
    [
      "find",
      t("查找项目", "Find a project"),
      t(
        "按 / 聚焦搜索框，输入名称或路径的任意片段，按 Enter 即可打开首个匹配项。可按「最近使用」或「按名称」排序，选择会保存在当前浏览器中。",
        "Press / to reach the box; type any part of a name or a path, and Enter opens the first match. Last opened or Name sorts the list; the choice is kept on this browser.",
      ),
    ],
    [
      "row",
      t("将鼠标移至项目行", "Point at a row"),
      t(
        "可使用「共享」和「更多」操作（下载压缩包或 PDF、归档、移入回收站）。无需打开项目即可生成共享邀请；归档用于收纳已完成项目，回收站用于移除不再需要的项目。标题旁的「已归档」和「回收站」可切换视图，在其中可恢复或彻底移除项目。",
        "Share, and More: a zip or the PDF, Archive, and Move to the trash. Share gives you an invite without opening the project. Archive keeps a finished project out of the way; the trash puts one on the way out. Archived and Trash beside the heading open either view, where Restore brings a project back and Delete forgets it.",
      ),
    ],
    [
      "bar",
      t("工具栏", "The bar"),
      t(
        "包含写作助手设置、版本更新、反馈问题、本使用指南、未设密码时的锁定提示以及设置入口。鼠标悬停在各图标上可查看说明。",
        "What writes with you, updates, a problem report, this guide, a lock while the install has no password, and Settings. Each says what it is when you rest on it.",
      ),
    ],
    [
      "missing",
      t("提示文件夹不存在的项目", "A row that says the folder is gone"),
      t(
        "说明该文件夹已被移动或删除。点击「重新定位」可指向新位置；共享项目也可通过协作者的副本重新加入。",
        "It was moved or deleted. Find it points TexBang at where it is now; a shared project can also be rejoined from your collaborators' copies.",
      ),
    ],
  ];
}
