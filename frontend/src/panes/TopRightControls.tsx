import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { APPEARANCE_CHANGED, interfacePreset } from "../appearance";
import { themeMetaOf, type ThemePresetId } from "../themes";
import { Pressable } from "../ui/controls";
import { ChevronDownIcon, PaletteIcon } from "../ui/icons";

const ThemeGallery = lazy(() => import("./ThemeGallery"));

/** Top-right theme switcher control shared across Projects, Workspace, and Reader.
 *
 *  `compact` fits inside the 36 px workspace header band without colliding with
 *  the pane's fold or reading/writing-mode click gestures. The full 16-theme
 *  gallery popover is lazy-loaded on first open so `bundle.initial_kb` stays
 *  well within budget.
 */
export default function TopRightControls({
  compact = false,
  className,
}: {
  compact?: boolean;
  className?: string;
}) {
  const [preset, setPreset] = useState<ThemePresetId>(() => interfacePreset());
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const sync = () => setPreset(interfacePreset());
    window.addEventListener(APPEARANCE_CHANGED, sync);
    return () => window.removeEventListener(APPEARANCE_CHANGED, sync);
  }, []);

  const meta = themeMetaOf(preset);

  return (
    <div
      className={`nx-top-controls${compact ? " nx-top-controls-compact" : ""}${className ? ` ${className}` : ""}`}
      onClick={(event) => event.stopPropagation()}
      onDoubleClick={(event) => event.stopPropagation()}
    >
      <Pressable
        ref={triggerRef}
        className={`nx-theme-trigger${compact ? " nx-theme-trigger-compact" : ""}`}
        aria-label={`Switch theme (${meta.nameEn})`}
        title={`Theme: ${meta.nameEn}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        data-open={open || undefined}
        data-testid="theme-switcher"
        onClick={() => setOpen((current) => !current)}
      >
        {compact ? (
          <>
            <PaletteIcon size={14} />
            <span className="nx-theme-trigger-dot" aria-hidden="true" />
          </>
        ) : (
          <>
            <span className="nx-theme-trigger-dots" aria-hidden="true">
              <span className="nx-theme-dot nx-theme-dot-pen" />
              <span className="nx-theme-dot nx-theme-dot-hint" />
              <span className="nx-theme-dot nx-theme-dot-warn" />
            </span>
            <span className="nx-theme-trigger-label">{meta.nameEn}</span>
            <ChevronDownIcon size={11} />
          </>
        )}
      </Pressable>
      {open ? (
        <Suspense fallback={null}>
          <ThemeGallery
            open={open}
            activePreset={preset}
            anchor={triggerRef}
            onClose={() => setOpen(false)}
          />
        </Suspense>
      ) : null}
    </div>
  );
}
