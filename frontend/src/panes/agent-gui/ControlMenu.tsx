import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useViewportSize } from "../../hooks/useViewport";
import { usePick } from "../../i18n";
import { under } from "../../place-menu";
import { Pressable } from "../../ui/controls";
import { CheckIcon, ChevronDownIcon } from "../../ui/icons";
import { Menu, MenuHeader, MenuItem } from "../../ui/Menu";

/** The composer scrolls in a shallow dock. Put its menus in the zoomed
 *  shell so the dock never clips a long model list or a session title. */
export function ControlMenu({
  name, label, value, icon, disabled, width = 256, align = "left", children,
}: {
  name: string;
  label: string;
  value?: string;
  icon?: ReactNode;
  disabled?: boolean;
  width?: number;
  align?: "left" | "right";
  children: (close: () => void) => ReactNode;
}) {
  const anchor = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const viewport = useViewportSize();
  const size = Math.min(width, viewport.width - 16);
  const wanted = useMemo(() => open ? under(anchor.current, size, align) : null,
    [open, size, align, viewport]);
  const close = () => {
    setOpen(false);
    anchor.current?.focus({ preventScroll: true });
  };

  useEffect(() => {
    if (!open) return;
    if (disabled) { setOpen(false); return; }
    if (!anchor.current || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      if (!entry.contentRect.width) setOpen(false);
    });
    observer.observe(anchor.current);
    return () => observer.disconnect();
  }, [open, disabled]);

  const title = value ? `${label} · ${value}` : label;
  return (
    <>
      <Pressable ref={anchor} className={`nx-mode-chip nx-gui-${name}`} data-testid={`gui-${name}`}
        aria-haspopup="menu" aria-expanded={open} aria-label={title} title={title}
        data-on={open || undefined} disabled={disabled} onClick={() => setOpen(!open)}>
        {icon}
        {value && <><span className="truncate">{value}</span><ChevronDownIcon size={11} /></>}
      </Pressable>
      {open && createPortal(
        <Menu open wanted={wanted} onClose={close} anchor={anchor} width={size} label={label}
          className="nx-gui-menu" testid={`gui-${name}-menu`}>
          {children(close)}
        </Menu>,
        document.getElementById("root") ?? document.body,
      )}
    </>
  );
}

type Choice<T> = { id: T; name: string; note?: string };

export function ChoiceMenu<T extends string>({
  name, label, value, choices, disabled, onChange, icon,
}: {
  name: string;
  label: string;
  value: T;
  choices: readonly Choice<T>[];
  disabled: boolean;
  onChange: (value: T) => void;
  icon?: ReactNode;
}) {
  const t = usePick();
  const selected = choices.find((item) => item.id === value);
  return (
    <ControlMenu name={name} label={label} value={selected?.name || value || t("默认", "Default")} icon={icon}
      disabled={disabled} width={name === "effort" ? 196 : 280} align={name === "mode" ? "left" : "right"}>
      {(close) => (
        <>
          <MenuHeader>{label}</MenuHeader>
          {choices.map((choice) => (
            <MenuItem key={choice.id} role="menuitemradio" aria-checked={choice.id === value}
              title={choice.id || choice.name} note={choice.note}
              hint={choice.id === value ? <CheckIcon size={14} /> : undefined}
              onClick={() => {
                close();
                if (choice.id !== value) onChange(choice.id);
              }}>
              {choice.name}
            </MenuItem>
          ))}
        </>
      )}
    </ControlMenu>
  );
}
