import { afterEach, describe, expect, test } from "vitest";
import HomeMark from "./HomeMark";
import { mount } from "./ui/mount";

let mounted: ReturnType<typeof mount> | null = null;

afterEach(() => {
  mounted?.unmount();
  mounted = null;
});

describe("HomeMark", () => {
  test("draws a pure flat 2.5D theme-adaptive house with zero gradients or hardcoded fills", () => {
    mounted = mount(<HomeMark size={20} />);
    const svg = mounted.container.querySelector("svg.nx-home-mark");
    expect(svg).not.toBeNull();
    expect(svg?.querySelectorAll("linearGradient, radialGradient")).toHaveLength(0);
    expect(svg?.querySelectorAll("polygon").length).toBeGreaterThanOrEqual(8);
    // Every fill must come from theme CSS classes, never inline hex strings.
    expect(svg?.innerHTML).not.toMatch(/#[0-9a-fA-F]{3,6}/);
  });
});
