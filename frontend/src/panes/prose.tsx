import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { copyText } from "../copy-path";
import { loadKatex, loaded, projectMacros } from "./katex-load";
import { Button } from "../ui/Button";
import { ExternalLink, linkable } from "../ui/controls";

/** Just enough Markdown for what an agent writes about a document.
 *
 *  A library would be 40 KB to render seven constructs, and would bring its
 *  own opinions about typography into a column whose type is the app's
 *  own.  Anything not handled here is left as the literal text the model
 *  wrote, which is the honest failure mode.  Maths is the exception that
 *  earns a library, since an answer about a thesis is full of it and the
 *  source of an equation is not how a writer reads one: KaTeX, which the
 *  editor's hover already fetches, and only once there is maths to set.
 */

/** Every block carries `line`, the 1-based source line it starts on, and
 *  a list carries one per item.  The chat never reads them; the Markdown
 *  pane does, so a double-click on the rendering can say which line of
 *  the file it landed on, the way SyncTeX does for the page.  A code
 *  block's line is its opening fence, so its text begins one below.
 *  A table's line is its header's, and its body rows carry one each. */
export type Block =
  | { kind: "paragraph"; text: string; line: number }
  | { kind: "code"; text: string; language: string; line: number }
  | { kind: "heading"; text: string; level: number; line: number }
  | ListBlock
  | { kind: "quote"; text: string; line: number }
  | TableBlock;

/** A list.  `start` is the number its first item was written with, so a
 *  numbered list an unindented paragraph splits in two goes on counting
 *  where it left off; it is 1 for a bulleted one.  An item's text keeps
 *  one line per source line, its continuation lines with their indent
 *  taken off and a blank line as an empty one, so `lines[i] + n` is the
 *  source line of the item's `n`th line.  `parts[i]` is that text read
 *  as blocks of its own, with their source lines, which is how an item
 *  holds a list under it, a fence or a second paragraph; `same` compares
 *  the text alone, since the parts follow from it. */
export type ListBlock = {
  kind: "list";
  items: string[];
  parts: Block[][];
  lines: number[];
  ordered: boolean;
  start: number;
  line: number;
};

/** A column's alignment, from the colons on the delimiter row; `null`
 *  when there are none, which draws as the start of the line. */
export type Align = "left" | "center" | "right" | null;

export type TableBlock = {
  kind: "table";
  header: string[];
  align: Align[];
  rows: string[][];
  lines: number[];
  line: number;
};

/** The row under a table's header: dashes, optionally colons, cells
 *  parted by pipes.  A pipe is required, since a line of dashes alone
 *  under text is how Markdown writes a heading or a rule. */
const DELIMITER = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

/** A row's cells: split on the pipes that are not escaped, with the
 *  outer pipes a row may start and end with dropped, and `\|` kept as
 *  the pipe it stands for. */
export function splitRow(line: string): string[] {
  let text = line.trim();
  if (text.startsWith("|")) text = text.slice(1);
  if (text.endsWith("|") && !text.endsWith("\\|")) text = text.slice(0, -1);
  return text.split(/(?<!\\)\|/).map((cell) => cell.trim().replace(/\\\|/g, "|"));
}

/** Whether a table starts at this line: a row with a pipe, and under it
 *  a delimiter row with as many cells.  The count is what keeps a
 *  sentence that happens to hold a pipe from becoming a table, and it
 *  is also why a table still streaming in reads as a paragraph until
 *  its delimiter row is whole. */
function tableAt(lines: string[], index: number): boolean {
  const next = lines[index + 1];
  if (next === undefined || !lines[index].includes("|")) return false;
  if (!next.includes("|") || !DELIMITER.test(next)) return false;
  return splitRow(lines[index]).length === splitRow(next).length;
}

function alignOf(cell: string): Align {
  const left = cell.startsWith(":");
  const right = cell.endsWith(":");
  if (left && right) return "center";
  if (right) return "right";
  if (left) return "left";
  return null;
}

/** The start of a list item: a bullet, or a number with a full stop or
 *  a bracket, then a space. */
const MARKER = /^\s*([-*+]|\d+[.)])\s+/;

/** A line's indent in columns, a tab counting four. */
function indentOf(line: string): number {
  return /^[ \t]*/.exec(line)![0].replace(/\t/g, "    ").length;
}

/** Whether a line belongs to the list item above it, whose marker is
 *  `outer` columns in: indented two columns or more past the marker.
 *  That takes an item's explanation, which a model writes three spaces
 *  in under "1. ", and a list under the item, at two spaces or at the
 *  item's text.  An unindented line is not taken, though CommonMark's
 *  lazy continuation would take one straight under an item, because "a
 *  list, then a sentence" with no blank line between is the commoner
 *  thing for a model to mean by it. */
function within(line: string, outer: number): boolean {
  return line.trim() !== "" && indentOf(line) >= outer + 2;
}

/** An item's lines as text of its own: the continuation lines lose the
 *  indent they share, so a list or a fence under the item starts at the
 *  edge and is read as one, and a blank line stays an empty line. */
function itemText(first: string, rest: string[]): string {
  const shared = Math.min(...rest.filter((line) => line.trim()).map(indentOf));
  const cut = (line: string) => {
    let column = 0;
    let at = 0;
    while (at < line.length && column < shared && /[ \t]/.test(line[at])) {
      column += line[at] === "\t" ? 4 : 1;
      at += 1;
    }
    return line.slice(at);
  };
  return [first, ...rest.map((line) => (line.trim() ? cut(line) : ""))].join("\n");
}

/** The blocks of a Markdown text.  `base` is the number of source lines
 *  above it, for a list item's own text, so its blocks carry the lines
 *  of the file they came from. */
export function parseBlocks(source: string, base = 0): Block[] {
  const lines = source.replace(/\r\n/g, "\n").split("\n");
  const blocks: Block[] = [];
  let index = 0;

  while (index < lines.length) {
    const line = lines[index];
    const at = base + index + 1;

    if (line.startsWith("```")) {
      const language = line.slice(3).trim();
      const body: string[] = [];
      index += 1;
      while (index < lines.length && !lines[index].startsWith("```")) {
        body.push(lines[index]);
        index += 1;
      }
      index += 1;   // the closing fence
      blocks.push({ kind: "code", text: body.join("\n"), language, line: at });
      continue;
    }

    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    if (heading) {
      blocks.push({
        kind: "heading",
        level: heading[1].length,
        text: heading[2],
        line: at,
      });
      index += 1;
      continue;
    }

    if (tableAt(lines, index)) {
      const header = splitRow(line);
      const align = splitRow(lines[index + 1]).map(alignOf);
      const rows: string[][] = [];
      const rowLines: number[] = [];
      index += 2;
      while (index < lines.length && lines[index].trim() && lines[index].includes("|")) {
        // A row with too few cells is padded and one with too many is
        // cut, so every row has the header's columns.
        const cells = splitRow(lines[index]).slice(0, header.length);
        while (cells.length < header.length) cells.push("");
        rows.push(cells);
        rowLines.push(base + index + 1);
        index += 1;
      }
      blocks.push({ kind: "table", header, align, rows, lines: rowLines, line: at });
      continue;
    }

    if (MARKER.test(line)) {
      const ordered = /^\s*\d/.test(line);
      const start = ordered ? Number(/\d+/.exec(line)![0]) : 1;
      const outer = indentOf(line);
      // Another item of this list: a marker of the same kind, not
      // indented far enough to belong to the item above.  One of the
      // other kind ends the list, as a bullet after "1." starts its own.
      const sibling = (text: string) =>
        MARKER.test(text) && !within(text, outer) && /^\s*\d/.test(text) === ordered;
      const firsts: string[] = [];
      const rests: string[][] = [];
      const itemLines: number[] = [];
      while (index < lines.length) {
        const here = lines[index];
        if (sibling(here)) {
          firsts.push(here.replace(MARKER, ""));
          rests.push([]);
          itemLines.push(base + index + 1);
          index += 1;
          continue;
        }
        if (within(here, outer)) {
          rests[rests.length - 1].push(here);
          index += 1;
          continue;
        }
        // A blank line ends the list only if what follows it is not more
        // of the list: an indented paragraph of the last item, or another
        // item, which is how a loose list is written.
        let next = index;
        while (next < lines.length && !lines[next].trim()) next += 1;
        if (next === index || next === lines.length) break;
        const after = lines[next];
        if (within(after, outer)) {
          rests[rests.length - 1].push(...lines.slice(index, next + 1));
          index = next + 1;
          continue;
        }
        if (sibling(after)) {
          index = next;
          continue;
        }
        break;
      }
      const items = firsts.map((first, at) => itemText(first, rests[at]));
      const parts = items.map((item, at) => parseBlocks(item, itemLines[at] - 1));
      blocks.push({ kind: "list", items, parts, lines: itemLines, ordered, start, line: at });
      continue;
    }

    if (line.startsWith("> ")) {
      const body: string[] = [];
      while (index < lines.length && lines[index].startsWith("> ")) {
        body.push(lines[index].slice(2));
        index += 1;
      }
      blocks.push({ kind: "quote", text: body.join("\n"), line: at });
      continue;
    }

    if (!line.trim()) {
      index += 1;
      continue;
    }

    const body: string[] = [];
    while (
      index < lines.length &&
      lines[index].trim() &&
      !lines[index].startsWith("```") &&
      !/^(#{1,4})\s/.test(lines[index]) &&
      !MARKER.test(lines[index]) &&
      // A table may follow a sentence with no blank line between, as a
      // model often writes "Here they are:" straight above one.
      !tableAt(lines, index)
    ) {
      body.push(lines[index]);
      index += 1;
    }
    blocks.push({ kind: "paragraph", text: body.join("\n"), line: at });
  }

  return blocks;
}

/** Inline spans: code, links, bold, italic, maths.  Code wins, so `**` inside a
 *  path is left alone -- which matters when the paths are LaTeX -- and so
 *  an address inside backticks stays code.
 *
 *  A link is `[words](address)` or a bare `http://` or `https://` address.
 *  Only those two schemes and `mailto:` become links (`linkable`, in the
 *  kit): a reply is written partly from files other people wrote, so a
 *  `javascript:` or `data:` address in it is left as the literal text the
 *  model wrote, which is the honest failure this renderer keeps to.  A
 *  bare address gives back the full stop, comma or closing bracket that
 *  ends the sentence around it, so "see https://doi.org/x." links the
 *  address and not the stop. */
const INLINE = new RegExp(
  [
    "(`[^`]+`)",
    // [words](address), the address allowed one level of brackets, as a
    // Wikipedia address has.
    "(\\[[^\\]\\n]+\\]\\((?:[^()\\s]|\\([^()\\s]*\\))+\\))",
    "(https?:\\/\\/[^\\s<>\"'`]+)",
    "(\\*\\*[^*]+\\*\\*)",
    "(\\*[^*\\n]+\\*)",
    "(_[^_\\n]+_)",
    // Display maths, $$...$$ or \[...\], and inline maths, \(...\) or
    // $...$.  An inline dollar must hug its maths on both sides and not be
    // followed by a digit, Pandoc's rule, so "between $5 and $10" stays
    // prose.
    "(\\$\\$[\\s\\S]+?\\$\\$|\\\\\\[[\\s\\S]+?\\\\\\])",
    "(\\\\\\([\\s\\S]+?\\\\\\)|\\$(?![\\s$])(?:\\\\[\\s\\S]|[^$\\\\])+?(?<![\\s\\\\])\\$(?!\\d))",
  ].join("|"),
  "g",
);

/** What a bare address gives back to the sentence: trailing punctuation,
 *  and a closing bracket the address did not open. */
function trimAddress(address: string): string {
  let end = address.length;
  for (;;) {
    const last = address[end - 1];
    if (!last) break;
    const kept = address.slice(0, end);
    if (".,;:!?'\"]".includes(last)) {
      end -= 1;
    } else if (last === ")" && (kept.match(/\(/g) ?? []).length < (kept.match(/\)/g) ?? []).length) {
      end -= 1;
    } else {
      break;
    }
  }
  return address.slice(0, end);
}

/** Maths in prose, set by KaTeX with the project's macros.
 *
 *  The library is fetched the first time an answer has maths in it; until
 *  it arrives, and for good if it cannot, the maths shows as the source
 *  the model wrote, in the code face, which is what a reader of LaTeX can
 *  still read.  An expression KaTeX cannot parse is shown the same way
 *  rather than as KaTeX's red error text, since the rest of the answer is
 *  still worth reading around it.  Display maths is its own line, and
 *  scrolls rather than widening the column. */
function Maths({ tex, source, display }: { tex: string; source: string; display: boolean }) {
  const [katex, setKatex] = useState(loaded);
  useEffect(() => {
    if (katex) return;
    let live = true;
    loadKatex().then((module) => live && setKatex(() => module)).catch(() => undefined);
    return () => {
      live = false;
    };
  }, [katex]);
  const html = useMemo(() => {
    if (!katex) return null;
    try {
      return katex.renderToString(tex, {
        displayMode: display, throwOnError: true, macros: projectMacros(),
      });
    } catch {
      return null;
    }
  }, [katex, tex, display]);
  if (html === null) {
    return <span className="t-code-sm" data-maths="source">{source}</span>;
  }
  return (
    <span
      className={display ? "nx-chat-maths block overflow-x-auto py-1" : "nx-chat-maths"}
      data-maths={display ? "display" : "inline"}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}

export function inline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  const pattern = new RegExp(INLINE.source, "g");
  let last = 0;
  let match: RegExpExecArray | null;
  let count = 0;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) nodes.push(text.slice(last, match.index));
    let token = match[0];
    const key = `${keyPrefix}-${count++}`;
    if (match[1]) {
      nodes.push(
        <code
          key={key}
          className="nx-code t-code-sm rounded-control bg-surface-2 px-0.75 py-px"
        >
          {token.slice(1, -1)}
        </code>,
      );
    } else if (match[2]) {
      const split = token.indexOf("](");
      const words = token.slice(1, split);
      const href = token.slice(split + 2, -1);
      nodes.push(
        linkable(href) ? (
          <ExternalLink key={key} href={href}>
            {words}
          </ExternalLink>
        ) : (
          token
        ),
      );
    } else if (match[3]) {
      token = trimAddress(token);
      pattern.lastIndex = match.index + token.length;
      nodes.push(
        <ExternalLink key={key} href={token}>
          {token}
        </ExternalLink>,
      );
    } else if (match[4]) {
      nodes.push(
        <strong key={key} className="font-semibold">
          {inline(token.slice(2, -2), key)}
        </strong>,
      );
    } else if (match[7] || match[8]) {
      const display = Boolean(match[7]);
      const fence = token.startsWith("$$") ? 2 : token.startsWith("$") ? 1 : 2;
      nodes.push(
        <Maths key={key} tex={token.slice(fence, -fence)} source={token} display={display} />,
      );
    } else {
      nodes.push(
        <em key={key} className="italic">
          {inline(token.slice(1, -1), key)}
        </em>,
      );
    }
    last = match.index + token.length;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}

/** Whether two blocks would render identically.
 *
 *  `parseBlocks` builds fresh objects every time it runs, so reference
 *  equality is always false and `memo` on its own would never skip
 *  anything. Comparing the text is what makes it work, and it is cheap
 *  next to what it saves: while an answer streams in, every block but the
 *  last is unchanged, and this is the difference between React rebuilding
 *  the whole message twenty times a second and rebuilding its final
 *  paragraph.
 *
 *  The source lines are deliberately not compared: the chat draws
 *  nothing from them, and a message re-parsed after a line was added
 *  above a block would otherwise redraw every block below it for no
 *  visible change.  The Markdown pane, which does draw them, compares
 *  them as well (`sameWithLines` in `markdown-source.ts`).
 */
export function same(before: { block: Block }, after: { block: Block }): boolean {
  const one = before.block;
  const two = after.block;
  if (one.kind !== two.kind) return false;
  if (one.kind === "list" && two.kind === "list") {
    return (
      one.ordered === two.ordered
      && one.start === two.start
      && one.items.length === two.items.length
      && one.items.every((item, at) => item === two.items[at])
    );
  }
  if (one.kind === "heading" && two.kind === "heading") {
    return one.level === two.level && one.text === two.text;
  }
  if (one.kind === "code" && two.kind === "code") {
    return one.language === two.language && one.text === two.text;
  }
  if (one.kind === "table" && two.kind === "table") {
    const cells = (a: string[], b: string[]) =>
      a.length === b.length && a.every((cell, at) => cell === b[at]);
    return (
      cells(one.header, two.header)
      && one.align.every((side, at) => side === two.align[at])
      && one.rows.length === two.rows.length
      && one.rows.every((row, at) => cells(row, two.rows[at]))
    );
  }
  return "text" in one && "text" in two && one.text === two.text;
}

const alignClass = (side: Align) =>
  side === "center" ? "text-center" : side === "right" ? "text-right" : "text-left";

/** How a cell takes a narrow column.  Left to the browser, a table in
 *  the Claude column shrank every cell to its longest word, so "Figure
 *  1" and "212 KB" stood on two lines and a path broke at each hyphen.
 *  A short cell, or one with no space in it such as a path, keeps its
 *  line and the box scrolls instead; a sentence wraps, but no narrower
 *  than 12 rem. */
const fitCell = (cell: string) =>
  cell.length > 40 && /\s/.test(cell.trim()) ? "min-w-48" : "whitespace-nowrap";

/** A table, as the table hover card draws a LaTeX one: the header at
 *  600 with the one hairline under it, no rules between rows, air
 *  instead, figures tabular so a column of numbers lines up.  At the
 *  interface size rather than the prose's, since a table is read across
 *  and down.  A table wider than its column scrolls inside its own box,
 *  which in the Claude column is most tables of five columns or more.
 *
 *  `withLines` writes the source line of the table and of each row into
 *  `data-line`, which the Markdown pane reads on a double-click and the
 *  chat has no use for. */
export function Table(
  { block, id, withLines = false }: { block: TableBlock; id: string; withLines?: boolean },
) {
  const line = (at: number) => (withLines ? at : undefined);
  return (
    <div className="overflow-x-auto" data-testid="prose-table" data-line={line(block.line)}>
      <table className="t-ui border-collapse tabular-nums">
        <thead>
          <tr data-line={line(block.line)}>
            {block.header.map((cell, column) => (
              <th
                key={column}
                className={`border-b border-line py-1 pr-4 align-top font-semibold last:pr-0 ${alignClass(block.align[column])} ${fitCell(cell)}`}
              >
                {inline(cell, `${id}-h${column}`)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {block.rows.map((row, at) => (
            <tr key={at} data-line={line(block.lines[at])}>
              {row.map((cell, column) => (
                <td
                  key={column}
                  className={`py-1 pr-4 align-top last:pr-0 ${alignClass(block.align[column])} ${fitCell(cell)}`}
                >
                  {inline(cell, `${id}-${at}-${column}`)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** A list, for the chat and the Markdown pane alike.  An item of one
 *  paragraph is drawn as its text, keeping the breaks of its
 *  continuation lines as a paragraph does.  Any other item is its own
 *  blocks, drawn by the caller's `render` so the chat and the pane each
 *  keep their look: a list under the item sits 4 px below the line above
 *  it, as the items do, and a paragraph or a fence 8 px, a blank line's
 *  worth.  An ordered list that does not start at 1 says so with
 *  `start`, so a list split by a paragraph goes on counting.
 *
 *  `withLines` writes the source line of the list and of each item into
 *  `data-line`, which the Markdown pane reads on a double-click; `inset`
 *  is the room for the markers, which the pane's wider measure gives
 *  more of. */
export function List(
  { block, id, render, withLines = false, inset = "pl-5" }:
  {
    block: ListBlock;
    id: string;
    render: (block: Block, id: string) => ReactNode;
    withLines?: boolean;
    inset?: "pl-5" | "pl-6";
  },
) {
  const Tag = block.ordered ? "ol" : "ul";
  return (
    <Tag
      className={`flex flex-col gap-1 ${inset} ${block.ordered ? "list-decimal" : "list-disc"}`}
      start={block.ordered && block.start !== 1 ? block.start : undefined}
      data-line={withLines ? block.line : undefined}
    >
      {block.items.map((item, at) => {
        const parts = block.parts[at];
        const key = `${id}-${at}`;
        const plain = parts.length === 0 || (parts.length === 1 && parts[0].kind === "paragraph");
        return (
          <li key={key} data-line={withLines ? block.lines[at] : undefined}>
            {plain ? (
              <span className="whitespace-pre-wrap">{inline(item, key)}</span>
            ) : (
              parts.map((part, n) => (
                <div key={n} className={n === 0 ? undefined : part.kind === "list" ? "mt-1" : "mt-2"}>
                  {render(part, `${key}-${n}`)}
                </div>
              ))
            )}
          </li>
        );
      })}
    </Tag>
  );
}

const Rendered = memo(function Rendered(
  { block, id: key }: { block: Block; id: string },
) {
  if (block.kind === "code") {
    return (
      <div className="group relative">
        <pre className="nx-code t-code-sm overflow-x-auto rounded-control bg-surface-2 p-2">
          {block.text}
        </pre>
        <CopyButton text={block.text} />
      </div>
    );
  }
  if (block.kind === "heading") {
    return (
      <div className="t-ui-lg text-ink">{inline(block.text, key)}</div>
    );
  }
  if (block.kind === "list") {
    return <List block={block} id={key} render={(part, at) => <Rendered block={part} id={at} />} />;
  }
  if (block.kind === "quote") {
    return (
      <blockquote className="border-l-2 border-line pl-3 italic text-ink-2">
        {inline(block.text, key)}
      </blockquote>
    );
  }
  if (block.kind === "table") return <Table block={block} id={key} />;
  return <p className="whitespace-pre-wrap">{inline(block.text, key)}</p>;
}, same);

/** Copy on a code block.
 *
 *  What an agent writes in a code block is usually meant to be taken
 *  somewhere: a command to run, a preamble line to paste. Selecting the
 *  text of a `<pre>` by hand works and is the wrong tool for a thing that
 *  happens every conversation. Its own component because `Rendered` is
 *  memoised on the block and the "Copied" moment is state that must not
 *  break that.
 *
 *  Hidden until hover only where hover exists (`hoverable:`), the way the
 *  error drawer's Copy is, so a finger sees it; and the same clipboard
 *  call, so a browser that refuses is refused in one place. */
function CopyButton({ text }: { text: string }) {
  const [said, setSaid] = useState<"" | "Copied" | "Could not copy">("");
  const timerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
  }, []);
  return (
    <Button
      variant="ghost"
      size="inline"
      className="absolute right-1 top-1 hoverable:opacity-0 hoverable:group-hover:opacity-100 focus:opacity-100"
      data-testid="code-copy"
      onClick={() => {
        void copyText(text).then((ok) => {
          setSaid(ok ? "Copied" : "Could not copy");
          if (timerRef.current !== null) window.clearTimeout(timerRef.current);
          timerRef.current = window.setTimeout(() => {
            timerRef.current = null;
            setSaid("");
          }, 1500);
        });
      }}
    >
      {said || "Copy"}
    </Button>
  );
}

export default function Prose({ text }: { text: string }) {
  // Parsed once per distinct message rather than once per render: a chat
  // re-renders for reasons that have nothing to do with any one message.
  const blocks = useMemo(() => parseBlocks(text), [text]);
  return (
    <div className="nx-reply t-prose flex flex-col gap-3 text-ink">
      {blocks.map((block, index) => (
        <Rendered key={`b${index}`} id={`b${index}`} block={block} />
      ))}
    </div>
  );
}
