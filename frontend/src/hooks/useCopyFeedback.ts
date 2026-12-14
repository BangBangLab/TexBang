import { useCallback, useEffect, useRef, useState } from "react";
import { copyText } from "../copy-path";

/** Copy text with timed status feedback that cleans up its timer on unmount. */
export function useCopyFeedback<K extends string = "copied">(durationMs = 1800) {
  const [copiedKey, setCopiedKey] = useState<K | "">("");
  const timerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearTimer();
    };
  }, [clearTimer]);

  const copy = useCallback(
    async (text: string, key: K = "copied" as K): Promise<boolean> => {
      const ok = await copyText(text);
      if (!mountedRef.current) return ok;
      clearTimer();
      if (ok) {
        setCopiedKey(key);
        timerRef.current = window.setTimeout(() => {
          timerRef.current = null;
          if (mountedRef.current) setCopiedKey("");
        }, durationMs);
      } else {
        setCopiedKey("");
      }
      return ok;
    },
    [clearTimer, durationMs],
  );

  return {
    copied: copiedKey !== "",
    copiedKey,
    copy,
    reset: useCallback(() => {
      clearTimer();
      setCopiedKey("");
    }, [clearTimer]),
  };
}
