import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { createPortal } from "react-dom";
import { applyThemePreset } from "../appearance";
import { useLocale, type Locale } from "../i18n";
import { useCoreT } from "../i18n/core";
import { under, useOnScreen } from "../place-menu";
import {
  DARK_PRESETS,
  LIGHT_PRESETS,
  presetClassOf,
  themeMetaOf,
  type ThemeMeta,
  type ThemePresetId,
} from "../themes";
import { IconButton } from "../ui/Button";
import { Pressable } from "../ui/controls";
import { shellTheme } from "../ui/FloatingCard";
import { CheckIcon, CloseIcon } from "../ui/icons";
import { useDismiss } from "../useDismiss";
import { viewportWidth } from "../viewport";
import ThemePreviewThumb from "./ThemePreviewThumb";

const MAX_PANEL_WIDTH = 684;

function galleryWidth(): number {
  return Math.min(MAX_PANEL_WIDTH, Math.max(300, Math.floor(viewportWidth() - 24)));
}

function ThemeCard({
  meta,
  locale,
  active,
  onSelect,
}: {
  meta: ThemeMeta;
  locale: Locale;
  active: boolean;
  onSelect: (id: ThemePresetId) => void;
}) {
  const title = locale === "zh-CN" ? meta.nameZh : meta.nameEn;
  const tag = locale === "zh-CN" ? meta.tagZh : meta.tagEn;

  return (
    <Pressable
      className="nx-theme-card"
      data-active={active || undefined}
      data-mode={meta.mode}
      data-testid={`theme-card-${meta.id}`}
      aria-pressed={active}
      onClick={() => onSelect(meta.id)}
    >
      <ThemePreviewThumb meta={meta} />
      <div className="nx-theme-card-foot">
        <span className="nx-theme-card-name">
          <span className="nx-theme-card-title">{title}</span>
          <span className="nx-theme-card-tag">{tag}</span>
        </span>
        <span
          className={`nx-theme-swatches nx-theme-${meta.mode} ${presetClassOf(meta.id)}`}
          aria-hidden="true"
        >
          <span className="nx-theme-dot nx-theme-dot-pen" />
          <span className="nx-theme-dot nx-theme-dot-hint" />
          <span className="nx-theme-dot nx-theme-dot-tint" />
        </span>
        {active ? (
          <span className="nx-theme-active-badge" aria-hidden="true">
            <CheckIcon size={11} />
          </span>
        ) : null}
      </div>
    </Pressable>
  );
}

/** Floating 16-theme gallery popover with pure-HTML abstract WebUI thumbnails.
 *
 *  Portaled into `#root` so it stays in the zoomed shell coordinate space used
 *  by `place-menu.ts` while escaping any header container query or overlay
 *  transform. Lazy-loaded by `TopRightControls` so the initial bundle stays
 *  lean.
 */
export default function ThemeGallery({
  open,
  activePreset,
  anchor,
  onClose,
}: {
  open: boolean;
  activePreset: ThemePresetId;
  anchor: RefObject<HTMLElement | null>;
  onClose: () => void;
}) {
  const locale = useLocale();
  const t = useCoreT();
  const panelRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(galleryWidth);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (!open) return;
    const onResize = () => {
      setWidth(galleryWidth());
      setRevision((count) => count + 1);
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, [open]);

  const wanted = useMemo(
    () => (open ? under(anchor.current, width, "right", 6) : null),
    [open, anchor, width, revision],
  );
  const placed = useOnScreen(panelRef, wanted, `${width}:${revision}`);
  useDismiss(panelRef, open, onClose, anchor);

  if (!open || !wanted) return null;

  const at = placed ?? { left: wanted.left, top: wanted.top };
  const activeMeta = themeMetaOf(activePreset);
  const activeTitle = locale === "zh-CN" ? activeMeta.nameZh : activeMeta.nameEn;
  const narrow = width < 560;
  const host = document.getElementById("root") ?? document.body;

  const select = (preset: ThemePresetId) => {
    applyThemePreset(preset);
  };

  return createPortal(
    <div
      ref={panelRef}
      role="dialog"
      aria-label={t("theme.title")}
      data-testid="theme-popover"
      data-narrow={narrow || undefined}
      className={`nx-theme-gallery nx-arrive ${shellTheme()}`}
      style={{ left: at.left, top: at.top, width }}
      onClick={(event) => event.stopPropagation()}
      onDoubleClick={(event) => event.stopPropagation()}
    >
      <div className="nx-theme-gallery-head">
        <div className="nx-theme-gallery-title-wrap">
          <span className="nx-theme-gallery-title">{t("theme.title")}</span>
          <span className="nx-theme-gallery-pill" data-testid="theme-active-name">
            {activeTitle}
          </span>
        </div>
        <span className="nx-theme-gallery-sub">{t("theme.summary")}</span>
        <IconButton
          label={t("theme.close")}
          data-testid="theme-popover-close"
          onClick={onClose}
        >
          <CloseIcon size={14} />
        </IconButton>
      </div>

      <div className="nx-theme-gallery-body">
        <div className="nx-theme-section">
          <div className="nx-theme-section-head">
            <span>{t("theme.lightGroup")}</span>
            <span className="nx-theme-section-count">{LIGHT_PRESETS.length}</span>
          </div>
          <div className="nx-theme-grid" data-testid="theme-grid-light">
            {LIGHT_PRESETS.map((meta) => (
              <ThemeCard
                key={meta.id}
                meta={meta}
                locale={locale}
                active={meta.id === activePreset}
                onSelect={select}
              />
            ))}
          </div>
        </div>

        <div className="nx-theme-section">
          <div className="nx-theme-section-head">
            <span>{t("theme.darkGroup")}</span>
            <span className="nx-theme-section-count">{DARK_PRESETS.length}</span>
          </div>
          <div className="nx-theme-grid" data-testid="theme-grid-dark">
            {DARK_PRESETS.map((meta) => (
              <ThemeCard
                key={meta.id}
                meta={meta}
                locale={locale}
                active={meta.id === activePreset}
                onSelect={select}
              />
            ))}
          </div>
        </div>
      </div>
    </div>,
    host,
  );
}
