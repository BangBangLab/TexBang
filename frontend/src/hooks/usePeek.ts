/** Shared hover-peek state machine for the left drawer peek and right agent peek.
 *
 *  Unifies open/leave timers (with unmount cleanup), focus preservation,
 *  typing-guard checks, Escape and outside-pointer dismissal, and fold phases.
 */

import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { useFold } from "../motion";
import { useLatestRef } from "./useStableHooks";

/** Hand the keyboard back to where it was before a peek took it, or blur
 *  the active element when nothing held focus before. */
export function giveFocusBack(to: HTMLElement | null): void {
  if (to && to !== document.body && to.isConnected) {
    to.focus({ preventScroll: true });
    return;
  }
  (document.activeElement as HTMLElement | null)?.blur();
}

/** Whether focus is currently inside a text control within `el`. */
export function isTypingInside(el: HTMLElement | null): boolean {
  const active = document.activeElement as HTMLElement | null;
  return (
    !!active &&
    !!el?.contains(active) &&
    (active.matches("input, textarea, select") || active.isContentEditable)
  );
}

export type UsePeekOptions = {
  /** Container element of the peek surface. */
  el: RefObject<HTMLElement | null>;
  /** Milliseconds to wait after the pointer leaves before closing. */
  leaveDelay: number;
  /** Optional predicate returning true for nodes outside `el` that should not dismiss on press. */
  ignoreOutsidePress?: (target: Node) => boolean;
};

export function usePeek<T>({ el, leaveDelay, ignoreOutsidePress }: UsePeekOptions) {
  const [value, setValue] = useState<T | null>(null);
  const valueRef = useRef<T | null>(null);
  valueRef.current = value;
  const stillRef = useRef(false);
  const fold = useFold(value !== null, stillRef);
  const timers = useRef({ open: 0, leave: 0 });
  const fromRef = useRef<HTMLElement | null>(null);
  const pressedRef = useRef(false);
  const ignoreOutsideRef = useLatestRef(ignoreOutsidePress);

  const cancelOpen = useCallback(() => {
    window.clearTimeout(timers.current.open);
    timers.current.open = 0;
  }, []);

  const cancelLeave = useCallback(() => {
    window.clearTimeout(timers.current.leave);
    timers.current.leave = 0;
  }, []);

  const hide = useCallback(
    (now: boolean, extraStill = false) => {
      cancelOpen();
      cancelLeave();
      pressedRef.current = false;
      if (valueRef.current === null) return;
      stillRef.current = now || extraStill;
      setValue(null);
    },
    [cancelOpen, cancelLeave],
  );

  const openNow = useCallback(
    (next: T, still?: boolean) => {
      cancelOpen();
      cancelLeave();
      if (valueRef.current === null) pressedRef.current = false;
      if (still !== undefined) stillRef.current = still;
      setValue(next);
    },
    [cancelOpen, cancelLeave],
  );

  const scheduleOpen = useCallback(
    (next: T, delay: number, still = false) => {
      cancelOpen();
      cancelLeave();
      timers.current.open = window.setTimeout(() => {
        timers.current.open = 0;
        if (valueRef.current === null) pressedRef.current = false;
        fromRef.current = document.activeElement as HTMLElement | null;
        stillRef.current = still;
        setValue(next);
      }, delay);
    },
    [cancelOpen, cancelLeave],
  );

  const leaveSoon = useCallback(() => {
    cancelLeave();
    if (valueRef.current === null || isTypingInside(el.current)) return;
    timers.current.leave = window.setTimeout(() => {
      timers.current.leave = 0;
      if (!isTypingInside(el.current)) hide(false);
    }, leaveDelay);
  }, [cancelLeave, el, hide, leaveDelay]);

  const markPressed = useCallback(() => {
    if (valueRef.current === null) return;
    pressedRef.current = true;
    cancelLeave();
  }, [cancelLeave]);

  const restoreUnexpectedFocus = useCallback(() => {
    if (valueRef.current !== null && !pressedRef.current) {
      giveFocusBack(fromRef.current);
    }
  }, []);

  useEffect(() => {
    if (fold === "open" || fold === "closed") stillRef.current = false;
  }, [fold]);

  useEffect(() => {
    return () => {
      cancelOpen();
      cancelLeave();
    };
  }, [cancelOpen, cancelLeave]);

  useEffect(() => {
    if (value === null) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      hide(true);
    };
    const onPress = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (el.current?.contains(target)) return;
      if (ignoreOutsideRef.current?.(target)) return;
      hide(true);
    };
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("pointerdown", onPress, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("pointerdown", onPress, true);
    };
  }, [value, el, hide, ignoreOutsideRef]);

  return {
    value,
    valueRef,
    fold,
    stillRef,
    timers,
    fromRef,
    pressedRef,
    openNow,
    scheduleOpen,
    hide,
    leaveSoon,
    cancelOpen,
    cancelLeave,
    markPressed,
    restoreUnexpectedFocus,
  };
}
