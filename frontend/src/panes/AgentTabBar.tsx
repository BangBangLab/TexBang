import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { createPortal } from "react-dom";
import { agentName } from "../agent-name";
import type { AgentWindow } from "../api";
import { usePick } from "../i18n";
import { atPointer, claimsRightClick, type Wanted } from "../place-menu";
import { IconButton } from "../ui/Button";
import { Heading, Pressable } from "../ui/controls";
import { HarnessIcon } from "../ui/HarnessIcons";
import { ArrowUpRightIcon, ChevronDownIcon } from "../ui/icons";
import { Menu, MenuDivider, MenuHeader, MenuItem } from "../ui/Menu";
import {
  computeDropTarget,
  labelForAgentWindow,
  MAX_AGENT_WINDOWS,
  reorderList,
  type DropTarget,
} from "./agent-windows";

const DRAG_THRESHOLD_PX = 5;
const MENU_WIDTH = 204;

type DragState = {
  id: string;
  index: number;
  target: DropTarget | null;
};

/** VS Code-style Coding Agent tab strip inside `chat-header`.
 *
 *  - With 1 window: preserves the classic `.nx-column-agent` heading control
 *    (`data-testid="agent-open"`) with the new-window arrow beside it.
 *  - With 2 to 4 windows: renders compact draggable cards. Clicking an inactive
 *    card switches immediately; clicking the active card opens AgentSheet to
 *    switch or configure that card; dragging horizontally reorders cards; and
 *    right-clicking any card opens a kit Menu with Change/Configure and Close.
 */
export function AgentTabBar({
  windows,
  activeId,
  maxWindows = MAX_AGENT_WINDOWS,
  busy = false,
  onSelect,
  onConfigure,
  onAdd,
  onClose,
  onReorder,
}: {
  windows: readonly AgentWindow[];
  activeId: string | null;
  maxWindows?: number;
  busy?: boolean;
  onSelect: (windowId: string) => void;
  onConfigure: (windowId: string) => void;
  onAdd: () => void;
  onClose: (windowId: string) => void;
  onReorder: (order: string[]) => void;
}) {
  const t = usePick();
  const itemRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const suppressClickRef = useRef(false);
  const cleanupDragRef = useRef<(() => void) | null>(null);

  const [drag, setDrag] = useState<DragState | null>(null);
  const [menu, setMenu] = useState<{ windowId: string; at: Wanted } | null>(null);

  const closeMenu = useCallback(() => setMenu(null), []);

  useEffect(() => {
    if (menu && (windows.length <= 1 || !windows.some((w) => w.id === menu.windowId))) {
      setMenu(null);
    }
  }, [menu, windows]);

  useEffect(() => {
    return () => {
      cleanupDragRef.current?.();
    };
  }, []);

  const canMulti = windows.length > 1;
  const atLimit = windows.length >= maxWindows;

  const startDrag = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>, index: number, winId: string) => {
      if (!canMulti || event.button !== 0) return;
      cleanupDragRef.current?.();

      const startX = event.clientX;
      let moved = false;
      let latestTarget: DropTarget | null = null;
      let ended = false;

      const measureRects = () =>
        windows.map((w) => {
          const el = itemRefs.current.get(w.id);
          if (!el) return { left: 0, right: 0 };
          const box = el.getBoundingClientRect();
          return { left: box.left, right: box.right };
        });

      const onMove = (moveEvent: PointerEvent) => {
        if (ended) return;
        if (!moved) {
          if (Math.abs(moveEvent.clientX - startX) < DRAG_THRESHOLD_PX) return;
          moved = true;
          setMenu(null);
          document.body.classList.add("nx-reordering-agents");
        }
        const target = computeDropTarget(measureRects(), moveEvent.clientX, index);
        latestTarget = target;
        setDrag({ id: winId, index, target });
      };

      const finish = (endEvent?: PointerEvent) => {
        if (ended) return;
        ended = true;
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", finish);
        window.removeEventListener("pointercancel", finish);
        window.removeEventListener("blur", onBlur);
        document.body.classList.remove("nx-reordering-agents");
        if (cleanupDragRef.current === onBlur) cleanupDragRef.current = null;

        if (moved) {
          suppressClickRef.current = true;
          window.setTimeout(() => {
            suppressClickRef.current = false;
          }, 0);
          if (endEvent?.type === "pointerup" && latestTarget !== null) {
            const nextOrder = reorderList(windows, index, latestTarget.targetIndex).map((w) => w.id);
            onReorder(nextOrder);
          }
        }
        setDrag(null);
      };

      const onBlur = () => finish();
      cleanupDragRef.current = onBlur;
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", finish);
      window.addEventListener("pointercancel", finish);
      window.addEventListener("blur", onBlur);
    },
    [canMulti, onReorder, windows],
  );

  const onCardKeyDown = useCallback(
    (event: ReactKeyboardEvent<HTMLButtonElement>, index: number) => {
      if (!canMulti || !event.altKey) return;
      if (event.key === "ArrowLeft" && index > 0) {
        event.preventDefault();
        onReorder(reorderList(windows, index, index - 1).map((w) => w.id));
      } else if (event.key === "ArrowRight" && index < windows.length - 1) {
        event.preventDefault();
        onReorder(reorderList(windows, index, index + 1).map((w) => w.id));
      }
    },
    [canMulti, onReorder, windows],
  );

  const addButton = (
    <IconButton
      className="nx-agent-add"
      label={
        atLimit
          ? t(`最多可同时运行 ${maxWindows} 个写作助手`, `Up to ${maxWindows} coding agents open`)
          : t("在新窗口中启动助手", "Open a new agent window")
      }
      data-testid="agent-add"
      disabled={atLimit || busy}
      onClick={onAdd}
    >
      <ArrowUpRightIcon />
    </IconButton>
  );

  if (windows.length === 0) return null;

  if (windows.length === 1) {
    const only = windows[0];
    const label = labelForAgentWindow(only, windows);
    const titleLabel = t(
      `当前协作助手：${label}。点击切换或配置。`,
      `Writing with ${label}. Click to change.`,
    );
    return (
      <div className="nx-agent-strip" data-testid="agent-strip">
        <Heading level={2} className="flex min-w-0">
          <div
            className="nx-agent-card-slot"
            data-testid="agent-tab-0"
            data-agent-tab={only.id}
            data-agent-provider={only.provider}
            data-active="true"
          >
            <Pressable
              type="button"
              className="nx-column-agent"
              aria-label={titleLabel}
              title={titleLabel}
              data-testid="agent-open"
              disabled={busy}
              onClick={() => onConfigure(only.id)}
            >
              <HarnessIcon provider={only.provider} size={15} />
              <span className="nx-column-agent-name">{label}</span>
              <ChevronDownIcon size={11} />
            </Pressable>
          </div>
        </Heading>
        {addButton}
      </div>
    );
  }

  const menuWindow = menu ? windows.find((w) => w.id === menu.windowId) ?? null : null;

  return (
    <div className="nx-agent-strip" data-testid="agent-strip">
      <div
        role="group"
        aria-label={t("写作助手窗口", "Coding agent windows")}
        data-testid="agent-tabs"
        className="nx-agent-tabs no-scrollbar"
      >
        {windows.map((win, index) => {
          const isActive = win.id === activeId;
          const baseName = agentName(win.provider);
          const hasDupes = windows.filter((item) => item.provider === win.provider).length > 1;
          const label = labelForAgentWindow(win, windows);
          const isDragging = drag?.id === win.id;
          const dropBefore =
            drag?.target?.indicatorIndex === index && drag.target.edge === "before";
          const dropAfter =
            drag?.target?.indicatorIndex === index && drag.target.edge === "after";
          const ariaLabel = isActive
            ? t(
                `当前协作助手：${label}。点击切换或配置，拖拽可排序，右键可关闭。`,
                `Writing with ${label}. Click to change, drag to reorder, right-click to close.`,
              )
            : t(
                `切换到 ${label}。拖拽可排序，右键可关闭。`,
                `Switch to ${label}. Drag to reorder, right-click to close.`,
              );

          return (
            <div
              key={win.id}
              ref={(el) => {
                if (el) itemRefs.current.set(win.id, el);
                else itemRefs.current.delete(win.id);
              }}
              className="nx-agent-card-slot"
              data-testid={`agent-tab-${index}`}
              data-agent-tab={win.id}
              data-agent-provider={win.provider}
              data-active={isActive ? "true" : undefined}
              data-dragging={isDragging ? "true" : undefined}
              data-drop-before={dropBefore ? "true" : undefined}
              data-drop-after={dropAfter ? "true" : undefined}
              onPointerDown={(event) => startDrag(event, index, win.id)}
              onContextMenu={(event) => {
                if (!canMulti || !claimsRightClick(event)) return;
                event.preventDefault();
                setMenu({
                  windowId: win.id,
                  at: atPointer(event, event.currentTarget, MENU_WIDTH),
                });
              }}
            >
              <Pressable
                type="button"
                className="nx-column-agent nx-agent-card"
                aria-current={isActive ? "true" : undefined}
                aria-label={ariaLabel}
                title={label}
                data-testid={isActive ? "agent-open" : undefined}
                onKeyDown={(event) => onCardKeyDown(event, index)}
                onClick={() => {
                  if (suppressClickRef.current) return;
                  if (isActive) onConfigure(win.id);
                  else onSelect(win.id);
                }}
              >
                <HarnessIcon provider={win.provider} size={14} />
                <span className="nx-column-agent-name">{baseName}</span>
                {hasDupes ? <span className="nx-agent-seq">{` ${win.seq}`}</span> : null}
              </Pressable>
            </div>
          );
        })}
      </div>
      {addButton}

      {menu !== null && menuWindow !== null && typeof document !== "undefined"
        ? createPortal(
            <Menu
              open
              onClose={closeMenu}
              wanted={menu.at}
              testid="agent-tab-menu"
              width={MENU_WIDTH}
            >
              {menuWindow.id !== activeId ? (
                <MenuHeader>{labelForAgentWindow(menuWindow, windows)}</MenuHeader>
              ) : null}
              <MenuItem
                data-testid="agent-tab-configure"
                onClick={() => {
                  const targetId = menuWindow.id;
                  closeMenu();
                  onConfigure(targetId);
                }}
              >
                {t("切换或配置助手…", "Change or configure…")}
              </MenuItem>
              <MenuDivider />
              <MenuItem
                danger
                data-testid="agent-tab-close"
                onClick={() => {
                  const targetId = menuWindow.id;
                  closeMenu();
                  onClose(targetId);
                }}
              >
                {t("关闭助手", "Close agent")}
              </MenuItem>
            </Menu>,
            document.body,
          )
        : null}
    </div>
  );
}
