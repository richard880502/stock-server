import { describe, expect, it } from "vitest";
import { isTechSelection, TECH_INDUSTRY_NAMES, techIndustryCodes } from "./filter-bar";

describe("tech industry shortcut", () => {
  const industries = [
    { code: "24", name: "半導體業", count: 150 },
    { code: "01", name: "水泥工業", count: 7 },
    { code: "28", name: "電子零組件業", count: 200 },
    { code: "17", name: "金融保險業", count: 40 },
    { code: "30", name: "資訊服務業", count: 43 },
  ];

  it("lists the eight tech industries", () => {
    expect(TECH_INDUSTRY_NAMES).toHaveLength(8);
    expect(TECH_INDUSTRY_NAMES).toContain("半導體業");
    expect(TECH_INDUSTRY_NAMES).toContain("資訊服務業");
    expect(TECH_INDUSTRY_NAMES).not.toContain("金融保險業");
  });

  it("picks the codes of tech industries in the order they come", () => {
    expect(techIndustryCodes(industries)).toEqual(["24", "28", "30"]);
  });

  it("finds no codes when no tech industry is offered", () => {
    const nonTechIndustries = industries.filter((item) => item.code === "01" || item.code === "17");
    expect(techIndustryCodes(nonTechIndustries)).toEqual([]);
  });

  it("recognises the tech selection in any order", () => {
    expect(isTechSelection(["30", "24", "28"], ["24", "28", "30"])).toBe(true);
  });

  it("does not treat a partial or wider selection as the tech selection", () => {
    expect(isTechSelection(["24", "28"], ["24", "28", "30"])).toBe(false);
    expect(isTechSelection(["24", "28", "30", "17"], ["24", "28", "30"])).toBe(false);
  });

  it("is never active when there are no tech codes", () => {
    expect(isTechSelection([], [])).toBe(false);
  });
});
