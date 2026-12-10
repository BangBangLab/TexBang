import { presetClassOf, type ThemeMeta } from "../themes";

/** Pure-HTML abstract 2.5D WebUI thumbnail for a TexBang theme.
 *
 *  Applies the target theme's own CSS classes (`nx-theme-*` and
 *  `nx-preset-*`) directly onto the root block so every zone, tab, syntax
 *  line, PDF back-sheet, and AI strip renders with the live WCAG-certified
 *  tokens from `styles.css` rather than duplicated hex values.
 */
export default function ThemePreviewThumb({ meta }: { meta: ThemeMeta }) {
  return (
    <div
      className={`nx-mini-ui nx-theme-${meta.mode} ${presetClassOf(meta.id)}`}
      aria-hidden="true"
      data-testid={`theme-thumb-${meta.id}`}
    >
      <div className="nx-mini-top">
        <span className="nx-mini-brand" />
        <span className="nx-mini-tab nx-mini-tab-on" />
        <span className="nx-mini-tab" />
        <span className="nx-mini-top-gap" />
        <span className="nx-mini-pip nx-mini-pip-a" />
        <span className="nx-mini-pip nx-mini-pip-b" />
      </div>
      <div className="nx-mini-body">
        <div className="nx-mini-rail">
          <span className="nx-mini-rail-dot nx-mini-rail-dot-on" />
          <span className="nx-mini-rail-dot" />
          <span className="nx-mini-rail-dot" />
        </div>
        <div className="nx-mini-drawer">
          <span className="nx-mini-row nx-mini-row-on" />
          <span className="nx-mini-row" />
          <span className="nx-mini-row nx-mini-row-short" />
          <span className="nx-mini-row" />
        </div>
        <div className="nx-mini-editor">
          <span className="nx-mini-line nx-mini-line-pen" />
          <span className="nx-mini-line nx-mini-line-struct" />
          <span className="nx-mini-line nx-mini-line-ink" />
          <span className="nx-mini-line nx-mini-line-hint" />
          <span className="nx-mini-line nx-mini-line-short" />
        </div>
        <div className="nx-mini-preview">
          <div className="nx-mini-pdf">
            <span className="nx-mini-pdf-head" />
            <span className="nx-mini-pdf-line" />
            <span className="nx-mini-pdf-line nx-mini-pdf-accent" />
            <span className="nx-mini-pdf-line nx-mini-pdf-short" />
          </div>
        </div>
        <div className="nx-mini-chat">
          <span className="nx-mini-chat-head" />
          <span className="nx-mini-chat-turn" />
          <span className="nx-mini-chat-note" />
          <span className="nx-mini-chat-send" />
        </div>
      </div>
    </div>
  );
}
