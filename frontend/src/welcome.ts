import { pick, type Locale } from "./i18n";

/** What the agent says first, in a project with no conversation yet.
 *
 *  Written into the app rather than asked for: it is the same every time,
 *  it has to be right, and spending a model call on text the app already
 *  knows would be silly.  Kept to three paragraphs -- a first-time reader
 *  will not act on five -- with the two things worth doing turned into
 *  buttons beneath it rather than instructions to go and find something.
 */
/** The one sentence that differs by provider: the Claude agent has a shell
 *  and the OpenAI one deliberately does not, so promising to ask before
 *  running a command would be promising something that cannot happen.
 *
 *  It also has to stay true of whichever of the three positions the
 *  permission control is in, and it did not: it promised to ask before
 *  running a command, which is true at the first position and false at the
 *  other two. So it names the control rather than the behaviour, which is
 *  both accurate and more useful, since the writer may not know the control
 *  exists. */
export const welcome = (name: string, shell = true, locale?: Locale) => {
  const display = name === "the agent" ? pick("助手", name, locale) : name;
  const beyond = shell
    ? pick(
        "哪些操作需要提前询问你，由输入框下方的权限选项控制：默认会在运行终端命令或修改项目外文件前询问。",
        "What I ask about first is set by the control under the box: by default, a shell command or a file outside the project.",
        locale,
      )
    : pick(
        "修改项目外的文件前我会先询问你。",
        "A file outside the project I ask about first.",
        locale,
      );
  return pick(
    `你好，我是 ${display}，在这个项目中协助你写作。左侧用于编写 LaTeX 源码，中间是实时排版预览，停止输入约一秒后会自动重新编译。双击预览中的任意内容即可跳转到对应源码位置。

你可以让我撰写文字、制作表格和图表、处理参考文献，或修复编译报错。我会直接修改项目中的文件，每次改动都会在这里显示差异并提供撤销。${beyond}

做完下面几步（只需一分钟），我的帮助会更贴合你的需求：`,
    `I'm ${name}, working inside this project. You write LaTeX on the left; the middle is the real typeset page, rebuilt about a second after you stop typing. Double-click anything on it to jump to the source that made it.

Ask me for prose, tables, figures, citations, or a fix for whatever the compiler is complaining about. Edits to files in this project I make directly, and each one appears here with its diff and an undo. ${beyond}

Two things make me much better at this, and both take a minute:`,
    locale,
  );
};

export function welcomeActions(locale?: Locale) {
  return [
    {
      kind: "template" as const,
      label: pick("从基础文档开始", "Start from a basic document", locale),
      detail: pick(
        "包含公式、插图、表格和参考文献的完整示例页面，适合先开始写作、稍后再选模板。",
        "A page with maths, a figure, a table and a citation already working. For when you want to write now and decide on a template later.",
        locale,
      ),
    },
    {
      kind: "style" as const,
      label: pick("添加你的模板", "Add your template", locale),
      detail: pick(
        "学位论文规范、期刊投稿指南或类文件。我会按模板规则排版，而不是凭空猜测。",
        "Thesis guidelines, a journal's author instructions, a class file. I'll follow its rules instead of guessing.",
        locale,
      ),
    },
    {
      kind: "voice" as const,
      label: pick("添加写作样例", "Add a sample of your writing", locale),
      detail: pick(
        "你写过的论文或章节。我会学习你的行文风格和段落组织方式，避免生硬的机器腔。",
        "A paper or a chapter you wrote. I'll match how you build a paragraph rather than sounding like a model.",
        locale,
      ),
    },
  ];
}

export const WELCOME_ACTIONS = welcomeActions("en");
