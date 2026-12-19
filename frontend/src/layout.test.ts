import { describe, expect, it } from "vitest";

import {
  BREAKPOINTS,
  MIN_CHAT,
  MIN_EDITOR,
  MIN_PDF,
  breakpoints,
  clampWidths,
  dragBounds,
  drawerWidth,
  workspaceMinimum,
  nextFolded,
  type Widths,
} from "./layout";

const roomy: Widths = { rail: 240, editor: 0.5, chat: 380 };
const bothOpen = { editor: false, pdf: false };

describe("breakpoints", () => {
  it("changes exactly at the stated widths and not a pixel earlier", () => {
    expect(breakpoints(BREAKPOINTS.narrow)).toEqual({ narrow: false, tight: false, phone: false });
    expect(breakpoints(BREAKPOINTS.narrow - 1).narrow).toBe(true);
    expect(breakpoints(BREAKPOINTS.tight)).toEqual({ narrow: true, tight: false, phone: false });
    expect(breakpoints(BREAKPOINTS.tight - 1).tight).toBe(true);
    expect(breakpoints(BREAKPOINTS.phone).phone).toBe(false);
    expect(breakpoints(BREAKPOINTS.phone - 1).phone).toBe(true);
    expect(BREAKPOINTS.phone).toBe(720);
  });
});

describe("drawerWidth", () => {
  it("keeps the chosen rail width for docked drawers and peeks", () => {
    for (const width of [180, 240, 400]) expect(drawerWidth(width, 1440)).toBe(width);
  });

  it("fits a saved wide rail beside the visible bar on a phone", () => {
    expect(drawerWidth(400, 360)).toBe(316);
    expect(drawerWidth(240, 360)).toBe(240);
    expect(drawerWidth(400, 1440)).toBe(400);
  });
});

describe("clampWidths", () => {
  const workspace = workspaceMinimum(bothOpen);

  it("keeps a wide agent preference while shrinking the screen or zooming", () => {
    const preferred = { ...roomy, chat: 1340 };
    expect(clampWidths(preferred, 2000, workspace)).toEqual(preferred);
    expect(clampWidths(preferred, 1000, workspace).chat).toBe(800);
    expect(clampWidths(preferred, 375, workspace).chat).toBe(300);
    expect(clampWidths(preferred, 2000, workspace).chat).toBe(1340);
  });

  it("allows the Agent to overlap middle panes without squeezing the drawer", () => {
    expect(clampWidths({ ...roomy, chat: 1200 }, 1500, workspace)).toEqual({
      ...roomy, chat: 1200,
    });
    expect(clampWidths({ ...roomy, chat: 0 }, 1400, workspace).chat).toBe(MIN_CHAT);
  });

  it("constrains the docked drawer, reserving the activity bar and both dividers", () => {
    const wideRail = { ...roomy, rail: 400 };
    expect(clampWidths(wideRail, 1100, workspace).rail).toBe(1100 - 44 - 1 - 740 - 1);
    expect(clampWidths(wideRail, 1099, workspace).rail).toBe(400);
    const folded = workspaceMinimum({ editor: false, pdf: true });
    expect(folded).toBe(MIN_EDITOR + 28);
    expect(clampWidths(wideRail, 1100, folded).rail).toBe(400);
  });
});

describe("dragBounds", () => {
  it("lets the agent take 80% of the zoomed viewport even at the workspace minimum", () => {
    const room = { pair: 740, anchorWidth: 380, minPair: MIN_EDITOR + MIN_PDF };
    expect(dragBounds("chat", { ...room, viewport: 1600 })).toEqual({ min: 320, max: 1280 });
    expect(dragBounds("chat", { ...room, viewport: 850 })).toEqual({ min: 320, max: 680 });
    expect(dragBounds("chat", { ...room, viewport: 360 })).toEqual({ min: 288, max: 288 });
  });

  it("never returns a ceiling below its own floor", () => {
    const bounds = dragBounds("rail", { viewport: 1100, pair: 400, anchorWidth: 180, minPair: 740 });
    expect(bounds.max).toBeGreaterThanOrEqual(bounds.min);
  });

  it("splits the pair between the two minimums", () => {
    const bounds = dragBounds("split", { viewport: 1600, pair: 1000, anchorWidth: 500, minPair: 740 });
    expect(bounds.min).toBe(MIN_EDITOR);
    expect(bounds.max).toBe(1000 - MIN_PDF);
  });
});

describe("nextFolded", () => {
  const open = { rail: false, editor: false, pdf: false, chat: false };

  it("keeps one of the two middle panes open", () => {
    const noSource = nextFolded(open, "editor");
    expect(noSource.editor).toBe(true);
    expect(noSource.pdf).toBe(false);
    const noPreview = nextFolded(noSource, "pdf");
    expect(noPreview.pdf).toBe(true);
    expect(noPreview.editor).toBe(false);
  });

  it("unfolds without touching the other one", () => {
    const folded = nextFolded(open, "editor");
    expect(nextFolded(folded, "editor")).toEqual(open);
  });

  it("leaves the side panes to themselves", () => {
    expect(nextFolded(open, "rail").rail).toBe(true);
    expect(nextFolded(open, "chat").chat).toBe(true);
  });
});
