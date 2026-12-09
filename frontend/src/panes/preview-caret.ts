type Caret = { node: Node; offset: number };
export type TextCaret = { node: Text; offset: number };

/** Read the native insertion boundary in Chromium and Firefox. */
export function caretAt(doc: Document, x: number, y: number): Caret | null {
  const browser = doc as Document & {
    caretPositionFromPoint?: (x: number, y: number) => { offsetNode: Node; offset: number } | null;
    caretRangeFromPoint?: (x: number, y: number) => Range | null;
  };
  const point = browser.caretPositionFromPoint?.(x, y);
  if (point) return { node: point.offsetNode, offset: point.offset };
  const range = browser.caretRangeFromPoint?.(x, y);
  return range ? { node: range.startContainer, offset: range.startOffset } : null;
}

export function asTextCaret(caret: Caret | null): TextCaret | null {
  if (!caret) return null;
  const { node, offset } = caret;
  if (node.nodeType === Node.TEXT_NODE) return { node: node as Text, offset };
  // A caret before or after an inline element can be expressed as a child
  // index on its parent. Take the corresponding edge of that child's text.
  const after = node.childNodes[offset];
  const adjacent = after ?? node.childNodes[offset - 1];
  if (!adjacent || !node.ownerDocument) return null;
  const walker = node.ownerDocument.createTreeWalker(adjacent, NodeFilter.SHOW_TEXT);
  const text = adjacent.nodeType === Node.TEXT_NODE ? adjacent : after ? walker.firstChild() : walker.lastChild();
  return text ? { node: text as Text, offset: after ? 0 : (text as Text).length } : null;
}

/** Use the inside of a sorted DOM range. An end at offset zero in the next
 *  text node belongs to the last selected character of the preceding node. */
export function selectionCaret(range: Range, edge: "start" | "end"): TextCaret | null {
  const start = edge === "start";
  const node = start ? range.startContainer : range.endContainer;
  const offset = start ? range.startOffset : range.endOffset;
  if (node.nodeType === Node.TEXT_NODE &&
      (start ? offset < (node as Text).length : offset > 0)) return { node: node as Text, offset };

  const root = range.commonAncestorContainer;
  if (!root.ownerDocument) return null;
  const walker = root.ownerDocument.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode(candidate) {
      const text = candidate as Text;
      const from = text === range.startContainer ? range.startOffset : 0;
      const to = text === range.endContainer ? range.endOffset : text.length;
      return from < to && range.intersectsNode(text) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
    },
  });
  const text = (start ? walker.firstChild() : walker.lastChild()) as Text | null;
  if (!text) return null;
  return { node: text, offset: start ? 0 : text.length };
}
