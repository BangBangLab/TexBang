/** Derive one gutter icon per line from the actual source decorations. */
import { Prec, RangeSet, StateField } from "@codemirror/state";
import { GutterMarker, gutter } from "@codemirror/view";
import { sourceField } from "../highlights/source";

class CommentIcon extends GutterMarker {
  constructor(readonly ids: string[], readonly tone: string) {
    super();
  }
  eq(other: CommentIcon) {
    return other.tone === this.tone && other.ids.join() === this.ids.join();
  }
  toDOM() {
    if (!this.ids.length) {
      // The gutter's spacer: its width, and nothing to find or click.
      const spacer = document.createElement("span");
      spacer.className = "nx-comment-spacer";
      return spacer;
    }
    const button = document.createElement("span");
    button.className = "nx-comment-icon";
    button.dataset.tone = this.tone;
    button.dataset.comments = this.ids.join(" ");
    button.setAttribute("role", "button");
    button.setAttribute(
      "aria-label", this.ids.length === 1 ? "Open the comment" : `Open ${this.ids.length} comments`,
    );
    // The set's speech bubble, at the gutter's size.
    button.innerHTML =
      '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" ' +
      'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<path d="M3 3h10a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H7.5l-3 2.5V11H3a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/>' +
      '<path d="M5 6h6M5 8.2h3.5"/></svg>';
    return button;
  }
}

const icons = StateField.define<RangeSet<GutterMarker>>({
  create: () => RangeSet.empty,
  update(current, tr) {
    const marks = tr.state.field(sourceField);
    if (marks === tr.startState.field(sourceField, false) && !tr.docChanged) return current;
    const lines = new Map<number, CommentIcon>();
    marks.between(0, tr.state.doc.length, (from, _to, value) => {
      const line = tr.state.doc.lineAt(from).from;
      const attr = value.spec.attributes;
      const icon = lines.get(line) ?? new CommentIcon([], attr["data-author"] === "agent" ? "agent" : attr["data-purpose"]);
      if (!icon.ids.includes(attr["data-highlight"])) icon.ids.push(attr["data-highlight"]);
      lines.set(line, icon);
    });
    return RangeSet.of([...lines].map(([line, icon]) => icon.range(line)), true);
  },
});

export const commentGutter = [icons, Prec.highest(gutter({
  class: "nx-comment-gutter", markers: view => view.state.field(icons),
}))];
