export const MIN_ZOOM = 0.25;
export const MAX_ZOOM = 3;

export function previewWheelDelta(event: WheelEvent): number | null {
  if (!event.ctrlKey && !event.metaKey) return null;
  const mode = event.deltaMode;
  // A trackpad reports pixels. A wheel can report lines or pages.
  const unit = mode === 1 ? 16 : mode === 2 ? 100 : 1;
  return event.deltaY * unit;
}

export function scaleWithWheel(scale: number, delta: number): number {
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, +(scale * Math.exp(-delta * 0.002)).toFixed(3)));
}
