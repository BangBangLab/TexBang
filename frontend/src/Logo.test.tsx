import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import Logo from "./Logo";

describe("TexBang 2.5D logo", () => {
  it("renders a flat-facet color-block SVG without gradients", () => {
    const html = renderToStaticMarkup(<Logo size={32} />);
    expect(html).toContain('aria-label="TexBang"');
    expect(html).toContain('width="32"');
    expect(html).toContain('height="32"');
    expect(html).toContain("nx-logo-pen-hi");
    expect(html).toContain("nx-logo-hint-hi");
    expect(html).toContain("nx-logo-slash-top");
    expect(html).not.toContain("linearGradient");
    expect(html).not.toContain("radialGradient");
  });

  it("defaults to 20px size", () => {
    const html = renderToStaticMarkup(<Logo />);
    expect(html).toContain('width="20"');
    expect(html).toContain('height="20"');
  });
});
