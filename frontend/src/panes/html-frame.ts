/** Shared helpers for same-origin HTML paper iframes (`HtmlPreview`, `HtmlSourceSync`, `highlights/adapters`). */

const WEB_BUILD_ID_RE = /\/web-builds\/([0-9a-f]{64})\//;

/** Visual-to-layout scale ratio of a scaled iframe element. */
export function iframeScale(frame: Element): number {
  const rect = frame.getBoundingClientRect();
  return rect.width / (frame.clientWidth || rect.width || 1);
}

/** Extract the 64-hex-char web build id from a `/web-builds/<id>/...` path. */
export function webBuildIdFromPath(path: string): string {
  return WEB_BUILD_ID_RE.exec(path)?.[1] ?? "";
}

/** Wait for `doc.fonts.ready` up to `timeoutMs`, returning a cancel handle so
 *  superseded frames or unmounted effects never fire stale callbacks. */
export function waitForFonts(
  doc: Document,
  timeoutMs = 2000,
): { promise: Promise<void>; cancel: () => void } {
  // Force layout before observing FontFaceSet so hidden iframes trigger webfont loads.
  doc.documentElement.getBoundingClientRect();
  if (!doc.fonts) {
    return { promise: Promise.resolve(), cancel: () => {} };
  }
  let done = false;
  let timer = 0;
  let finish = () => {};
  const promise = new Promise<void>((resolve) => {
    finish = () => {
      if (done) return;
      done = true;
      window.clearTimeout(timer);
      resolve();
    };
    timer = window.setTimeout(finish, timeoutMs);
    void doc.fonts.ready.then(finish, finish);
  });
  return { promise, cancel: finish };
}
