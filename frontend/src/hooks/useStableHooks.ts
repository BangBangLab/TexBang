/** Small React ref-stability primitives shared across long-lived panes.
 *
 *  Prevents live terminals, embedded iframes, SSE streams, and PDF/editor
 *  handles from restarting or thrashing when parent components re-render
 *  with fresh inline callbacks during resizes or locale switches.
 */

import { useEffect, useRef, type DependencyList, type MutableRefObject } from "react";

/** Keep a ref synchronized with the latest render value so long-lived effects
 *  can read current callbacks or props without listing them as dependencies. */
export function useLatestRef<T>(value: T): MutableRefObject<T> {
  const ref = useRef(value);
  ref.current = value;
  return ref;
}

/** Publish an imperative handle to a parent callback ref without re-running
 *  when the parent passes a fresh inline function, and always clear the
 *  handle to `null` when the child unmounts. */
export function usePublishedHandle<T>(
  handleRef: ((handle: T | null) => void) | undefined,
  create: () => T,
  deps: DependencyList,
): void {
  const callbackRef = useLatestRef(handleRef);
  const createRef = useLatestRef(create);

  useEffect(() => {
    callbackRef.current?.(createRef.current());
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  useEffect(() => {
    return () => {
      callbackRef.current?.(null);
    };
  }, [callbackRef]);
}
