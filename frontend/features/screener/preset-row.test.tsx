import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { META } from "./fixtures";
import { PresetRow } from "./preset-row";

const render = (selected: string) =>
  renderToStaticMarkup(createElement(PresetRow, { presets: META.presets, selected, onSelect: () => {} }));

describe("PresetRow", () => {
  it("shows the recommended zone first and keeps the rest folded", () => {
    const out = render("revenue_surprise");
    expect(out.indexOf("營收驚奇")).toBeLessThan(out.indexOf("更多條件（4）"));
    expect(out).not.toContain("推薦組合");
    expect(out).toContain('aria-expanded="false"');
    expect(out).toContain('hidden=""');
  });
  it("opens the folded zone when the selected preset is in it", () => {
    const out = render("balanced");
    expect(out).toContain('aria-expanded="true"');
    expect(out).not.toContain('hidden=""');
  });
});
