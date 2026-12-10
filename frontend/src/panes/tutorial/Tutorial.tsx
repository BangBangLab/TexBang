import { useMemo, useRef, useEffect } from "react";
import { CHORDED } from "../../actions";
import { useLocale, usePick } from "../../i18n";
import { IconButton } from "../../ui/Button";
import { Heading } from "../../ui/controls";
import { CloseIcon } from "../../ui/icons";
import {
  C, Contents, Figure, Key, Keys, Lead, P, Section, useCurrentSection, type Entry,
} from "./parts";

import tabStripLight from "./shots/tab-strip-light.png";
import tabStripDark from "./shots/tab-strip-dark.png";
import composerLight from "./shots/composer-row-light.png";
import composerDark from "./shots/composer-row-dark.png";
import cardLight from "./shots/permission-card-light.png";
import cardDark from "./shots/permission-card-dark.png";
import chipLight from "./shots/edit-chip-light.png";
import chipDark from "./shots/edit-chip-dark.png";
import errorsLight from "./shots/errors-light.png";
import errorsDark from "./shots/errors-dark.png";
import gitLight from "./shots/git-card-light.png";
import gitDark from "./shots/git-card-dark.png";

const ENTRY_DEFS: { id: string; zh: string; en: string }[] = [
  { id: "panes", zh: "四大面板", en: "The four panes" },
  { id: "sync", zh: "页面与源码联动", en: "The page and the source" },
  { id: "documents", zh: "多文档项目", en: "More than one document" },
  { id: "folding", zh: "收起、阅读与写作模式", en: "Folding, reading, writing" },
  { id: "errors", zh: "编译错误与拼写检查", en: "Errors and spelling" },
  { id: "agent", zh: "写作助手", en: "The agent" },
  { id: "context", zh: "模板与写作风格", en: "Your template and your voice" },
  { id: "references", zh: "参考文献", en: "References" },
  { id: "sharing", zh: "多人协作", en: "Writing it with somebody" },
  { id: "safety", zh: "历史与数据安全", en: "Nothing is lost" },
  { id: "keys", zh: "快捷键", en: "Keyboard" },
];

const IDS = ENTRY_DEFS.map((entry) => entry.id);

const CHORD_ZH: Record<string, string> = {
  save: "保存待写入的修改并立即编译文档",
  rail: "隐藏或显示左侧边栏",
  agent: "显示或隐藏助手面板，并聚焦输入框",
  "next-preview": "在已预览的文档之间切换",
  search: "在项目所有文件中查找和替换",
  "quick-open": "输入文件名快速打开文件",
  "next-tab": "下一个标签页",
  "previous-tab": "上一个标签页",
  "close-tab": "关闭当前标签页",
  "reopen-tab": "重新打开刚关闭的标签页",
  reading: "进入阅读模式；再按一次恢复原布局",
  writing: "进入写作模式；再按一次恢复原布局",
  "next-error": "跳转到下一个错误",
  "previous-error": "跳转到上一个错误",
  palette: "打开命令面板，输入即可搜索操作、设置和文件",
};

/** The tutorial, as a sheet you can read while you try what it describes.
 *
 *  It deliberately does not dismiss on an outside press, which every other
 *  card in this app does.  A tutorial whose third section says "a single
 *  click on a pane header folds that pane away" and then closes the instant
 *  you try it is worse than no tutorial at all.  `History` is the existing
 *  surface with the same property, and this borrows its chrome so it reads
 *  as the same kind of object rather than a new one. */
export default function Tutorial({
  right,
  onClose,
}: {
  right: number;
  onClose: () => void;
}) {
  const locale = useLocale();
  const t = usePick();
  const scroller = useRef<HTMLDivElement | null>(null);
  const returnTo = useRef<HTMLElement | null>(null);
  const first = useRef<HTMLButtonElement | null>(null);
  const ids = useMemo(() => IDS, []);
  const entries: Entry[] = useMemo(
    () => ENTRY_DEFS.map((entry) => ({ id: entry.id, label: locale === "zh-CN" ? entry.zh : entry.en })),
    [locale],
  );
  const current = useCurrentSection(scroller, ids);

  useEffect(() => {
    // The cog, which Settings focused on its way out.
    returnTo.current = document.activeElement as HTMLElement | null;
    const row = scroller.current
      ?.closest("[data-testid='tutorial']")
      ?.querySelector<HTMLElement>("[data-contents-row]");
    row?.focus();
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      // Focus is deliberately not trapped, so Escape has to leave the
      // composer and the filter boxes alone: closing the tutorial is not
      // what Escape means while you are typing into something.
      const active = document.activeElement as HTMLElement | null;
      if (active?.tagName === "TEXTAREA" || active?.tagName === "INPUT") return;
      // A sheet open over the tutorial owns that Escape; the tutorial takes
      // the next one.
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      onClose();
      returnTo.current?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const go = (id: string) => {
    scroller.current
      ?.querySelector(`[data-section="${id}"]`)
      ?.scrollIntoView({ block: "start" });
  };

  return (
    <div
      role="dialog"
      aria-labelledby="tutorial-heading"
      data-testid="tutorial"
      className="nx-slide-in nx-tutorial absolute inset-y-0 z-40 flex w-95 max-w-full flex-col"
      style={{ right }}
    >
      {/* The drawn panel: on the second surface with the float shadow and
          no border, a header row like the Claude column's, the contents as
          rows, and the prose below. */}
      <div className="nx-tutorial-head">
        <Heading level={2} id="tutorial-heading">{t("使用教程", "Tutorial")}</Heading>
        <IconButton
          ref={first}
          label={t("关闭使用教程", "Close the tutorial")}
          data-testid="tutorial-close"
          onClick={() => {
            onClose();
            returnTo.current?.focus();
          }}
        >
          <CloseIcon />
        </IconButton>
      </div>

      <Contents entries={entries} current={current} onGo={go} />

      <div
        ref={scroller}
        tabIndex={0}
        aria-label={t("使用教程", "Tutorial")}
        className="nx-tutorial-body flex min-h-0 flex-1 flex-col gap-6 overflow-auto"
      >
        <Section id="panes" n={1} title={t("四大面板", "The four panes")}>
          <Lead>
            {t(
              "最左侧是侧边栏与抽屉面板，中间偏左是源码编辑器，旁边是实时排版预览，右侧是写作助手。每个面板都可以收起，应用会自动记住你的布局。",
              "The bar and its drawer are on the left, your source in the middle, the typeset page beside it, and the agent on the right. Every one of them folds away, and the app remembers which.",
            )}
          </Lead>
          <P>
            {locale === "zh-CN" ? (
              <>
                这里没有手动保存按钮：你输入的内容会实时自动写入。默认开启<C>输入时自动编译</C>，停笔约一秒后预览就会自动更新，并且只增量编译当前所在章节，因此速度很快。每一栏底部都有状态条：源码栏显示上次编译耗时及是否需要重编，预览栏包含页码和缩放控制，抽屉底部可以反馈问题，助手栏底部显示项目累计用量。
              </>
            ) : (
              <>
                There is no save button. What you type is written as you type
                it, and with <C>Compile as you type</C> on, which it is to begin
                with, the page rebuilds about a second after you pause, and only
                the section you are in, which is why it is quick. Every column
                ends in a strip: the source&rsquo;s says how long the last build
                took and whether the page is behind the source, the page&rsquo;s
                holds the page number and the zoom, the drawer&rsquo;s is where
                to report a problem, and the agent&rsquo;s says what the
                conversations have cost.
              </>
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                <Key spec="Mod-S" /> 不是用来保存的（内容早已实时保存），而是跳过等待并立即编译。如果在设置中的<C>当前项目</C>里关闭了<C>输入时自动编译</C>，则只有在按下该快捷键或点击底部<C>编译</C>按钮时才会编译。
              </>
            ) : (
              <>
                <Key spec="Mod-S" /> does not save, because saving already
                happened. It skips the wait and builds now. With{" "}
                <C>Compile as you type</C> off, in Settings under{" "}
                <C>This project</C>, nothing builds until you press it or{" "}
                <C>Compile</C> in the strip.
              </>
            )}
          </P>
        </Section>

        <Section id="sync" n={2} title={t("页面与源码双向联动", "The page and the source are the same thing")}>
          <Lead>
            {t(
              "双击排版预览中的任意位置，编辑器就会跳转到生成该处内容的源码行。这是定位文字最快的方式，同样适用于表格、图注和公式。",
              "Double-click anything on the typeset page and the editor jumps to the line that produced it. That is the fastest way to find the sentence you are looking at, and it works in a table, a caption or an equation.",
            )}
          </Lead>
          <P>
            {locale === "zh-CN" ? (
              <>
                <Key spec="Mod-Enter" /> 执行反向跳转：将预览页面滚动到光标所在源码行对应的位置。
              </>
            ) : (
              <>
                <Key spec="Mod-Enter" /> goes the other way: it scrolls the page
                to whatever line your caret is on.
              </>
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                预览页面上的文字可以直接选中并复制，方便直接提取引文或数值，无需回到源码重写。聚焦预览面板时按 <Key spec="Mod-F" /> 可以在排版页面中搜索文字，而不是在源码中搜索。
              </>
            ) : (
              <>
                The text on the page can be selected and copied, so a quotation
                or a number can come straight out of the typeset document rather
                than being retyped from the source, and <Key spec="Mod-F" /> with
                the page in front finds on the page rather than in the source.
              </>
            )}
          </P>
        </Section>

        <Section id="documents" n={3} title={t("多文档项目", "More than one document")}>
          <Lead>
            {t(
              "一个项目常常包含多个文档。例如论文正文与补充材料放在同一目录下却互不引用，两者都需要分别编译和预览。",
              "A project is often more than one document. A paper and its supplementary information live in the same folder and neither includes the other, so both need building and both need a page to look at.",
            )}
          </Lead>
          <P>
            {locale === "zh-CN" ? (
              <>
                这里不限制单一主文档。任何包含独立 <C>\documentclass</C> 且未被其他文件引入的 <C>.tex</C> 文件都是一个文档，预览会自动跟随你当前正在编辑的内容：打开主文档会切到它的页面，打开子章节会自动切到通过 <C>\include</C> 引入它的顶层文档，无论嵌套多少层。预览标签栏末尾的 <C>+</C>（<C>预览其他文档</C>）会列出尚未打开预览的文档，每个文件的 <C>⋯</C> 菜单也提供同样入口以及对应 PDF。
              </>
            ) : (
              <>
                There is no main document. Any <C>.tex</C> file with its own{" "}
                <C>\documentclass</C> that nothing else reads is a document, and
                the page follows whatever you are writing: open a document and it
                comes to the front, open a chapter and the document that{" "}
                <C>\include</C>s it does, however many files deep. The{" "}
                <C>+</C> at the end of the preview tabs, <C>Preview another
                document</C>, lists the documents not yet on the strip, and each
                file&rsquo;s <C>⋯</C> menu offers the same thing, along with its PDF.
              </>
            )}
          </P>
          <P>
            {t(
              "每个文档都独立编译，各自保留页面、报错信息和滚动位置。修改子章节只会重新编译引入它的文档，不会干扰其他文档，因此多文档预览不会带来额外开销。",
              "Each document builds on its own and keeps its own page, its own errors and its own place in the scroll. Saving a chapter rebuilds the document that includes it and leaves the others alone, so a second preview costs nothing until something it reads changes.",
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                预览标签与源码互相跟随：打开文档会将其预览切到前台，点击预览标签会打开对应源码。使用 <Key spec="Mod-Alt-P" /> 可在已预览的文档间切换。
              </>
            ) : (
              <>
                The tabs and the source follow each other. Opening a document
                brings its page forward; clicking a tab opens its source.{" "}
                <Key spec="Mod-Alt-P" /> moves between them.
              </>
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                项目中的 Python 脚本同样会在源码区打开。点击标签栏末尾的 <C>运行</C> 或按 <Key spec="Mod-Enter" /> 即可执行脚本（运行期间按钮显示为 <C>停止</C>）。脚本的标准输出和生成的图表会以独立标签页显示在预览区中。
              </>
            ) : (
              <>
                A Python script in the project opens in the source pane like a
                chapter. <C>Run</C> at the end of its tab strip runs it, and{" "}
                <Key spec="Mod-Enter" /> does the same on a script rather than
                scrolling the page; it reads <C>Stop</C> while the run is going.
                What the script prints, and the figure it would have shown, is a
                tab on the preview strip beside the documents.
              </>
            )}
          </P>
        </Section>

        <Section id="folding" n={4} title={t("收起、阅读与写作模式", "Folding, reading and writing")}>
          <Lead>
            {t(
              "单击源码或预览面板当前激活的标签，即可收起该面板，留下一条窄边栏标记位置；再次点击边栏即可展开。点击标签右侧的空白区域效果相同。",
              "A single click on the tab in front, on either pane, folds that pane away, leaving a narrow strip that says where it went. Click the strip to bring it back. The empty run to the right of the tabs does the same, when there is one.",
            )}
          </Lead>
          <P>
            {t(
              "双击预览面板的当前标签可进入阅读模式，让页面占满整个窗口；再次双击即可精准还原之前的布局，包括原本已经收起的面板。",
              "A double-click on the preview's tab in front gives the page the whole window, which is reading mode. A second double-click puts your layout back exactly as it was, including anything you had already folded.",
            )}
          </P>
          <P>
            {t(
              "源码编辑器的当前标签支持同样的手势。写作模式会保留左侧抽屉，方便在章节间切换。点击其他未激活标签只会切换标签，不会触发收起。",
              "The editor has the same pair of gestures on its own tab in front. Writing mode keeps the drawer open, because somebody writing is still moving between chapters. Any other tab is only selected by a click, and a double-click on one selects it and folds nothing.",
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                两种模式都有对应快捷键：<Key spec="Mod-Alt-R" /> 切换阅读模式，<Key spec="Mod-Alt-E" /> 切换写作模式，再按一次恢复原布局。
              </>
            ) : (
              <>
                Both modes have a key as well: <Key spec="Mod-Alt-R" /> for
                reading and <Key spec="Mod-Alt-E" /> for writing, and the same
                key again puts your layout back.
              </>
            )}
          </P>
          <Figure
            light={tabStripLight}
            dark={tabStripDark}
            width={856}
            height={68}
            eager
            alt={t("包含两个已打开文件及其右侧空白区域的编辑器标签栏。", "The editor tab strip with two files open and empty space to the right of them.")}
            caption={t("最后一个标签右侧的空白处：双击这里可切换专注模式。", "The empty run to the right of the last tab. Double-click there.")}
          />
          <P>
            {locale === "zh-CN" ? (
              <>
                最左侧活动栏包含十一个图标：<C>文件</C>、<C>大纲</C>、<C>搜索</C>、<C>文献</C>、<C>历史</C>、<C>Git</C>、<C>协作者</C>、<C>构建</C>、<C>投稿检查</C>、<C>下载</C>和<C>回收站</C>，点击后在旁侧全高抽屉中显示。再次点击高亮按钮可收起抽屉，按 <Key spec="Mod-B" /> 可隐藏整个左栏。设置按钮位于底端，项目名称显示在顶部。
              </>
            ) : (
              <>
                The bar at the far left has eleven buttons, <C>Files</C>,{" "}
                <C>Sections</C>, <C>Search</C>, <C>References</C>, <C>History</C>,{" "}
                <C>Git</C>, <C>People</C>, <C>Build</C>, <C>Before you submit</C>,{" "}
                <C>Download</C> and <C>Deleted</C>, and one drawer beside it
                shows whichever you chose, at full height. A second press on the
                button that is lit folds the drawer away, and{" "}
                <Key spec="Mod-B" /> hides the whole column. The Settings button
                sits at the foot of the bar, and the project&rsquo;s name heads
                the column.
              </>
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                在源码中悬停可实时预览四类内容：悬停在公式上查看排版渲染，悬停在表格上查看表格预览，悬停在 <C>\includegraphics</C> 上查看插图与尺寸，悬停在 <C>\ref</C> 上查看目标图表或公式。在文件抽屉中悬停于图片或 PDF 行上也有同样预览。
              </>
            ) : (
              <>
                Four things render on hover in the source: rest the pointer on a
                formula and it appears typeset, on a table and it appears drawn,
                on an <C>\includegraphics</C> and the figure appears with its
                size, and on a <C>\ref</C> and the figure, table or equation it
                points at appears under what the reference says. The Files
                drawer does the same beside a row for an image or a PDF.
              </>
            )}
          </P>
          <P>
            {t(
              "窗口宽度低于 900 像素时，源码与预览会共用一个区域交替显示，因此上述收起与专注手势不会启用。",
              "Below 900 pixels of width the source and the page share one view and take turns, so neither gesture exists there.",
            )}
          </P>
        </Section>

        <Section id="errors" n={5} title={t("编译错误与拼写检查", "When it does not compile, and when it is misspelt")}>
          <Lead>
            {locale === "zh-CN" ? (
              <>
                LaTeX 报错的行旁会出现边栏标记，状态条也会统计错误数量。错误列表（即侧边栏中的<C>构建</C>抽屉）默认保持收起，不会在你打字时突然弹出打断阅读。
              </>
            ) : (
              <>
                A bar appears in the margin next to the line LaTeX complained
                about, and the status strip counts the errors. The list itself,
                the <C>Build</C> drawer on the bar, stays shut until you ask for
                it, because a drawer that opens itself while you are typing
                takes the page you were reading away.
              </>
            )}
          </Lead>
          <P>
            {locale === "zh-CN" ? (
              <>
                点击错误计数即可打开抽屉，或按 <C>F8</C> 直接跳到下一个错误并展开抽屉（<Key spec="Shift-F8" /> 跳回上一个）。顶部卡片会用简明语言解释首个错误并指出应从哪里着手排查：LaTeX 往往会把一个错误引发的连锁报错全部列出，因此最先出现的错误通常最有参考价值。抽屉底部提供「重新编译」按钮，双击活动栏上的构建图标也可立即重编。
              </>
            ) : (
              <>
                Click the count to open it, or press <C>F8</C>, which steps to the
                next error from anywhere and opens the drawer on the way;{" "}
                <Key spec="Shift-F8" /> steps back. The card at the top explains
                the first error in plain English and names the one to start
                from. Start there: LaTeX reports the consequences of a mistake
                as well as the mistake, so the last error is usually the least
                useful. The drawer has Rebuild at its foot, and double-clicking
                its button on the bar rebuilds too.
              </>
            )}
          </P>
          <Figure
            light={errorsLight}
            dark={errorsDark}
            width={240}
            height={330}
            alt={t("构建抽屉：包含编译状态、首个错误说明卡片以及下方的诊断列表。", "The Build drawer: the build's state, Start here explaining the first error, and the rows under it.")}
            caption={t("顶部卡片会指出最应优先处理的错误以及排查建议。", "Start here names the error to begin with, and what to try.")}
          />
          <P>
            {t(
              "以上错误解析全部由应用本地直接分析编译日志完成，无需调用任何模型。",
              "No model is involved in any of that. The explanations are the app's own reading of the log.",
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                在设置中的<C>写作辅助</C>开启<C>拼写检查</C>后，编辑器会按照文档声明的语言检查拼写。未识别的词会标出下划线；右键点击该词，或将光标置于词上并按 <Key spec="Mod-." />，即可将其加入项目词典，词典会随项目一起保存并与协作者共享。
              </>
            ) : (
              <>
                Spelling is checked in the source when <C>Spelling</C> is on,
                in Settings under <C>While you write</C>, in the language your
                document declares. A word it does not know is underlined;
                right-click it, or press <Key spec="Mod-." /> with the caret on
                it, to add it to the project&rsquo;s dictionary, which travels with the
                project and with anybody you share it with.
              </>
            )}
          </P>
        </Section>

        <Section id="agent" n={6} title={t("写作助手", "The agent")}>
          <Lead>
            {t(
              "助手可以直接编辑本项目中的文件。每次修改都会以卡片形式出现在对话流中，展开可查看差异对比，并可一键撤销，无需手动改回。",
              "It edits the files in this project directly. Each edit arrives in the panel as a chip you can open to see the diff, and undo without touching the editor.",
            )}
          </Lead>
          <Figure
            light={chipLight}
            dark={chipDark}
            width={744}
            height={316}
            alt={t("助手面板中的编辑卡片，展开后显示统一差异视图。", "An edit chip in the agent panel, opened to show a unified diff.")}
            caption={t("展开卡片可查看差异对比，点击「撤销」可将文件恢复原状。", "Open the chip for the diff. Undo puts the file back.")}
          />
          <P>
            {locale === "zh-CN" ? (
              <>
                在源码中选中一句或一段文字，上方会浮现一组快捷操作：<C>改写</C>、<C>精简</C>、<C>扩写</C>、<C>提问</C>。点击后会自动附上选中内容并将草稿填入输入框，方便你补充具体要求（例如「改写这段话，同时保留所有引用」）再发送。
              </>
            ) : (
              <>
                Select a sentence or a paragraph in the source and a row of verbs
                appears over it: <C>Reword</C>, <C>Shorten</C>, <C>Expand</C>,{" "}
                <C>Ask</C>. Each one writes the question into the box with the
                selection attached and leaves you to finish the sentence and
                press Send, because the second half of the instruction is usually
                the part that matters: reword this, and keep the citation.
              </>
            )}
          </P>
          <P>
            {t(
              "其他操作（如运行终端命令或写入项目外的文件）会先弹窗征求许可。确认卡片的按钮在出现后的三分之一秒内会防误触，避免光标移动过程中不小心点到允许。",
              "Anything else asks first: a shell command, or a write to a file outside this project. The buttons ignore clicks for a third of a second, so a card that appears under a moving cursor cannot be approved on the way past.",
            )}
          </P>
          <Figure
            light={cardLight}
            dark={cardDark}
            width={744}
            height={428}
            alt={t("显示待执行终端命令和四个决策按钮的权限确认卡片。", "A permission card showing a shell command and four buttons.")}
            caption={t("「始终允许」会按规则记住授权范围（按命令首词，含管道或重定向时按完整命令，文件则按具体路径）；「本次对话允许」在对话结束后失效。", "Allow always remembers a scope, not the button: a command by its first word, or by its exact text when it has pipes or redirects; a file by that file. For this conversation forgets it when the conversation ends.")}
          />
          <P>
            {locale === "zh-CN" ? (
              <>
                输入框下方的选项标签同时显示当前模型和权限模式，点击可打开设置菜单。权限模式分为三档：<C>先询问</C>即上述确认卡片模式；<C>自动执行</C>允许项目内的命令与编辑直接运行，但写入项目外文件或访问网络仍会询问；<C>全部自动</C>则不再弹出确认卡片。无论选择哪一档，所有操作记录都会完整保留在对话中。
              </>
            ) : (
              <>
                The chip under the box names the model and what it asks about,
                and opens a menu with both. What to ask about has three
                positions. <C>Asks first</C> is the cards above. <C>Auto</C> lets
                commands and edits inside the project run without asking and still
                asks about a write outside it or anything that reaches the
                internet. <C>Auto, all</C> stops the cards altogether. None of them stops the record: every action
                still appears in the conversation, saying it ran without asking.
              </>
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                输入框下方有三个按钮和发送图标：新建对话、添加附件和模型/权限菜单。面板顶部则提供历史对话、上下文与当前会话入口（悬停可见说明）；助手运行时顶部会显示当前进度和 <C>停止</C> 按钮。连续的工具调用会自动折叠为一行，点击可展开查看详情。
              </>
            ) : (
              <>
                Under the box there are three controls and the send glyph: new
                conversation, attach an image, and the chip. The column&rsquo;s header
                holds the rest, past conversations, what the agent reads and this
                session, as icon buttons that say their names on hover; while a turn runs the
                header shows what the agent is doing, and <C>Stop</C>. Runs of
                tool calls fold into one line you can open.
              </>
            )}
          </P>
          <Figure
            light={composerLight}
            dark={composerDark}
            width={736}
            height={224}
            alt={t("对话输入区：包含输入框、附件按钮、模型与权限切换标签和发送图标。", "The composer: the box, the attach button, the chip naming the model and what it asks about, and the send glyph.")}
            caption={t("输入框下方依次为附件、模型/权限设置与发送图标。Enter 发送，Shift-Enter 换行。", "Under the box: attach an image, the chip, and the send glyph. Enter sends; Shift-Enter breaks a line.")}
          />
          <P>
            {t(
              "开始新对话会清空当前界面和模型上下文，但会保留你让助手记住的项目笔记以及累计用量统计。旧对话会被归档保存而非删除，随时可在「历史对话」中重新打开。",
              "Starting a new conversation clears the panel and the model's memory of the chat, but keeps what it has been told to remember about the project, and keeps the tally of what this project has cost. The old conversation is filed away rather than deleted, and past conversations reopens any of them.",
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                按 <Key spec="Mod-Alt-A" /> 可显示或隐藏助手面板并将光标置于输入框。在面板内按 <C>Esc</C> 会停止正在进行的回复；空闲时则会关闭面板。
              </>
            ) : (
              <>
                <Key spec="Mod-Alt-A" /> shows and hides the panel and leaves the
                caret in the box. <C>Esc</C> in the panel stops a turn that is
                running, and closes the panel when nothing is.
              </>
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                你可以在<C>写作助手配置</C>面板中随时切换提供方：Claude、ChatGPT、本机模型，或完全不启用助手。点击右侧栏顶部的助手名称、设置中的<C>写作助手</C>项，或项目页工具栏的对应按钮均可打开。选择独立写作会直接隐藏聊天栏而不是置灰，其余功能不受任何影响。切换助手会结束当前已打开的对话，因为各对话归属于对应的提供方。
              </>
            ) : (
              <>
                Which agent answers is one sheet, <C>What writes with you</C>:
                Claude, ChatGPT or a model on this machine, or no agent at all.
                The name at the top of this column opens it, so does the{" "}
                <C>Writing agent</C> row in Settings, and so does the control on
                the projects screen&rsquo;s bar. Working on your own removes the chat
                column rather than greying it out, and everything else in the app
                is unchanged. Changing it closes whatever conversations are open,
                because each one belongs to the agent that was answering.
              </>
            )}
          </P>
        </Section>

        <Section id="context" n={7} title={t("让助手学习你的模板与风格", "Teaching it your template and your voice")}>
          <Lead>
            {t(
              "在助手栏顶部的「上下文」视图中，你可以上传必须遵循的格式规范（如学院论文手册、期刊投稿指南或类文件），以及代表你个人文风的写作样例（如已发表的论文）。",
              "What the agent reads, the third button in this column's header, takes a document you have to follow, such as a department handbook, a journal's author instructions or a class file, and a piece of writing that sounds like you, usually a paper you have already published.",
            )}
          </Lead>
          <P>
            {t(
              "助手只需阅读一次，并将其提炼为精简摘要保存，这样每轮对话都会遵循你的规范，而不会重复消耗整本手册的上下文。你随时可以在同一面板中查看并修正摘要内容。",
              "It reads each one once and keeps a distilled summary rather than the whole document, so the rules travel with every question without costing the length of a handbook each time. You can read and correct what it kept in that same view.",
            )}
          </P>
          <P>
            {t(
              "该视图还存放着助手的项目记忆。你可以让它记住项目约定，这些笔记在新建对话后依然有效；它本质上是纯文本文件，也可以直接手动编辑。",
              "The same view holds what it has been told to remember. Ask it to remember something about the project and the note survives a new conversation. It is a plain file, and you can edit it by hand.",
            )}
          </P>
        </Section>

        <Section id="references" n={8} title={t("杜绝编造的参考文献", "References it cannot invent")}>
          <Lead>
            {t(
              "需要引用文献时，助手会检索真实的学术目录，并通过 DOI 从出版商原始记录拉取条目。它绝不会凭空编造 BibTeX 条目，从源头避免参考文献出错。",
              "Ask for a citation and it searches real catalogues, then fetches the entry from the publisher's own record by DOI. It never composes a BibTeX entry from memory, which is the failure that matters most in a bibliography.",
            )}
          </Lead>
          <P>
            {locale === "zh-CN" ? (
              <>
                它还可以逐条核验已有文献库，或从 PDF 文件夹自动提取引用并逐篇核对原始论文信息，错误的 DOI 会被直接拒绝。在<C>文献</C>抽屉中可以管理这些 PDF，支持关键词搜索或粘贴 DOI，每条结果都会展示作者与摘要卡片。
              </>
            ) : (
              <>
                It can also check a bibliography you already have, entry by entry
                against those records, and fill one from a folder of PDFs, each
                checked against the paper it came from, so a wrong DOI is refused
                rather than added. The <C>References</C> drawer is where those PDFs
                live: one field takes a search or a pasted DOI, and each result
                has a card with its authors and abstract.
              </>
            )}
          </P>
        </Section>

        <Section id="sharing" n={9} title={t("与他人协作写作", "Writing it with somebody else")}>
          <Lead>
            {locale === "zh-CN" ? (
              <>
                通过左侧栏的<strong>协作者</strong>或项目列表中的「共享」可生成邀请链接。受邀者打开后会将整个项目（包括全部文件与历史版本）同步到本地文件夹，此后双方副本会自动保持同步。
              </>
            ) : (
              <>
                <strong>People</strong>, on the bar, or Share on the
                project&rsquo;s row in the list, gives you an invite to send. Whoever opens it gets the whole project, every file and
                what those files used to say, into a folder of their own, empty or
                already holding a copy, and from then on the two copies stay in
                step.
              </>
            )}
          </Lead>
          <P>
            {t(
              "双方都拥有完整副本，包含各自的文件、版本历史和 Git 仓库。即使一方离线，双方也可以继续独立写作；重新连线后，改动会自动合并而不会粗暴覆盖，无论是间隔一秒还是离线一下午都一样。",
              "Both of you keep a whole copy: your own files, your own version history, your own git repository. If their laptop is shut, or yours is, you both carry on writing; when you are back, the two sets of edits are merged rather than one of them being refused. That is as true of an afternoon apart as of a second.",
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                协作者的光标会以专属颜色显示在你的编辑器中，并在移动时短暂展示姓名；标签栏末尾也会显示在线成员（正在输入时为实心，仅在线查看时为空心）。点击该区域即可打开<C>协作者</C>面板，查看每个人当前所在文件或执行移除操作。历史版本中也会记录作者姓名，方便事后追溯是谁修改了哪一段。
              </>
            ) : (
              <>
                Their caret sits in your margin in their own colour and says
                their name for a moment whenever it moves, and a strip at the end
                of the tabs shows who else is here: filled in while they are
                typing, outlined while they are only there. A click on it opens
                <C>People</C>, where each of them has a row saying which file
                they are in, with Remove on it. Their name is on the
                versions they wrote, so a month later the history says who
                changed the paragraph.
              </>
            )}
          </P>
          <P>
            {t(
              "邀请链接即访问凭证，打开即可加入，仅限一次有效且一周后过期，请像保管密码一样谨慎发送。协作不依赖中心账号，每位协作者由公钥标识，两端直接进行端到端加密通信。",
              "An invite is a credential: whoever opens it joins. It works once and expires after a week, so send it the way you would send a password. There are no accounts and nothing in the middle: a collaborator is a public key, and the two installs talk directly, encrypted end to end.",
            )}
          </P>
          <P>
            {t(
              "共享项目没有单一所有者。任何成员都可以邀请新人或断开其他成员的连接，但断开连接只会停止后续同步，无法收回对方本地已有的副本。",
              "Nobody owns a shared project. Anyone in it can invite somebody else, and anyone can disconnect anybody, but disconnecting somebody does not take back the copy they already have. It stops the two of you syncing. It cannot unsend a paper.",
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                有两点值得注意：首先，双方各自维护独立的 <C>.git</C> 仓库，建议在无人同时编辑时再执行拉取（pull），因为拉取会整文件替换内容；其次，你与助手的对话完全属于你个人，正文协作共享但聊天记录不会同步给他人。
              </>
            ) : (
              <>
                Two things that are true and might not be obvious. Each of you
                keeps your own <C>.git</C>, so pull between sessions rather than
                during one: a pull replaces a whole file and will win against a
                collaborator&rsquo;s untouched paragraphs. And your conversation with
                the agent is yours: the writing is shared, the chat is not.
              </>
            )}
          </P>
        </Section>

        <Section id="safety" n={10} title={t("历史记录与数据安全", "Nothing is lost")}>
          <Lead>
            {t(
              "每次停顿都会自动留存一个版本。通过文件抽屉的行菜单或左侧「历史」按钮即可随时查阅旧版本，并按需恢复。浏览历史版本时编辑器处于只读状态；为某个版本命名即可永久保留。",
              "Every pause is a version. Open a file's history from the menu on its row in the Files drawer, or from the History button on the bar, read any earlier version, and put it back if you want it. A version you are reading cannot be typed into. Give one a name and it is kept for good.",
            )}
          </Lead>
          <P>
            {locale === "zh-CN" ? (
              <>
                同一菜单还支持创建文件副本，或在确认后清理文件历史。已删除的文件会进入<C>回收站</C>抽屉且永不自动清空，被删文件夹也可完整还原。在项目列表页也可以归档或删除整个项目，两者都可随时撤销，且磁盘上的原始文件不会被移动。
              </>
            ) : (
              <>
                The same menu duplicates a file, and can clear a file&rsquo;s history
                when you are sure. Deleted files go to the <C>Deleted</C> drawer,
                which never empties itself, and a deleted folder comes back
                whole. A whole project can be archived or put in the trash from
                its row on the projects screen, and both are undone from the view
                that holds them; nothing on disk moves.
              </>
            )}
          </P>
          <P>
            {locale === "zh-CN" ? (
              <>
                <C>Git</C> 抽屉可为尚未版本化的项目初始化仓库，并提供论文写作最常用的四项操作：查看更改、提交、推送和拉取。复杂分支操作建议留在终端中完成，工具更完善也更易恢复。
              </>
            ) : (
              <>
                The <C>Git</C> drawer offers a repository to a project that has
                none, and then does the four things a paper needs: see what
                changed, commit, push, pull. Branching stays in a
                terminal, where the tools are better and mistakes are
                recoverable.
              </>
            )}
          </P>
          <Figure
            light={gitLight}
            dark={gitDark}
            width={480}
            height={520}
            alt={t("Git 抽屉引导卡片，提示可使用 Git 为项目保存版本。", "The Git drawer offering to keep versions of the project with git.")}
            caption={t("引导只会出现一次；点击「暂不」可收起，日后点击「备份」可再次打开向导。", "Offered once. Not now puts it away, and Back up brings the wizard back later.")}
          />
          <P>
            {locale === "zh-CN" ? (
              <>
                TexBang 添加的全部元数据都存放在项目旁的 <C>.nexttex/</C> 文件夹中。删除该文件夹后，剩下的就是最纯粹的标准 LaTeX 项目。
              </>
            ) : (
              <>
                Everything TexBang adds lives in <C>.nexttex/</C> beside your
                files. Delete that folder and you have exactly the LaTeX project
                you started with.
              </>
            )}
          </P>
        </Section>

        <Section id="keys" n={11} title={t("快捷键", "Keyboard")}>
          <P>
            {locale === "zh-CN" ? (
              <>
                所有快捷键都同时列出了两种键盘写法。应用将 Mac 的 <C>⌘</C> 和其他系统的 <C>Ctrl</C> 视为同一修饰键，无论使用何种平台均可对应操作。
              </>
            ) : (
              <>
                Every chord is written for both keyboards. The app reads the Mac&rsquo;s{" "}
                <C>⌘</C> and everybody else&rsquo;s <C>Ctrl</C> as the same key, so
                either line is true wherever you are.
              </>
            )}
          </P>
          <Keys
            groups={[
              {
                // From the registry every chord is dispatched from, so this
                // list cannot say a key the app does not answer; the
                // README's table is checked against the same registry.
                where: t("全局通用", "Anywhere"),
                rows: CHORDED.map((action) => ({
                  spec: action.chord!,
                  does: locale === "zh-CN"
                    ? (CHORD_ZH[action.id] ?? action.does ?? action.label)
                    : (action.does ?? action.label),
                })),
              },
              {
                where: t("源码编辑器内", "In the source"),
                rows: [
                  { spec: "Mod-Enter", does: t("将预览滚动到当前行；在脚本中则运行脚本", "Scroll the page to the line you are on; in a script, run it") },
                  { spec: "Mod-F", does: t("在当前文件中查找和替换", "Find and replace in this file") },
                  { spec: "Mod-.", does: t("打开光标处词语的拼写与语法菜单", "The menu for the word under the caret") },
                  { spec: "Mod-click", does: t("跳转到 \\ref 对应的标签或 \\input 对应的文件", "Follow a \\ref to its label or an \\input to its file") },
                  { spec: "Alt-drag", does: t("列选择，便于编辑表格", "Select a column, for editing a table") },
                  { spec: "Mod-Alt-ArrowDown", does: t("在下一行添加光标；按 ↑ 在上一行添加", "A caret on the row below; ↑ for above") },
                  { key: t("↹ 或 ↵", "↹ or ↵"), does: t("在补全列表中接受建议", "In the completion list, take the suggestion") },
                  { key: "Esc", does: t("恢复为单个光标", "Back to one caret") },
                ],
              },
              {
                where: t("预览页面上", "On the page"),
                rows: [
                  { spec: "Mod-F", does: t("在排版页面中查找文字", "Find on the typeset page") },
                  { key: t("双击", "Double-click"), does: t("跳转到生成该处内容的源码行", "Go to the line that set this") },
                ],
              },
              {
                where: t("文件抽屉中", "In the Files drawer"),
                rows: [
                  { key: t("直接输入", "Typing"), does: t("快速跳转到匹配的文件", "Jumps to a file") },
                  { key: "F2, Delete", does: t("重命名、移入回收站", "Rename, move to trash") },
                ],
              },
              {
                where: t("写作助手栏中", "In the agent column"),
                rows: [
                  { key: "↵, ⇧↵", does: t("发送消息；换行", "Send; a new line") },
                  { key: "A, ⇧A, C, D", does: t("在权限卡片中：允许、始终允许、本次对话允许、拒绝", "In a permission card: allow, allow always, for this conversation, deny") },
                  { key: "Esc", does: t("若正在生成则停止当前轮次，否则关闭面板", "Stop the turn if one is running, otherwise close the panel") },
                ],
              },
            ]}
          />
          <P>
            {locale === "zh-CN" ? (
              <>
                不在输入框打字时，按 <C>Esc</C> 也可以关闭本教程。
              </>
            ) : (
              <>
                <C>Esc</C> closes this tutorial too, unless you are typing into
                something.
              </>
            )}
          </P>
          <p className="t-micro text-ink-3">
            {locale === "zh-CN" ? (
              <>
                安装说明和更详细的入门指南见项目 README 与 <C>docs/first-session.md</C>。
              </>
            ) : (
              <>
                Installing and a longer walkthrough are in the project&rsquo;s README
                and <C>docs/first-session.md</C>.
              </>
            )}
          </p>
        </Section>
      </div>
    </div>
  );
}
