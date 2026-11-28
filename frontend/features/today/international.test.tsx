import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { InternationalLinkage, InternationalSeries } from "@/lib/api/international";
import { InternationalBody } from "./international-card";
import { internationalFootnote, internationalHeadlines } from "./today-model";

const series = (key: string, over: Partial<InternationalSeries> = {}): InternationalSeries => ({
  key,
  label: key,
  unit: "點",
  value: 100,
  change: 1,
  change_pct: 1,
  date: "2026-11-27",
  available_at: "2026-11-28T06:00:00+08:00",
  stale: false,
  source: "test",
  reference_price: null,
  contract: null,
  volume: null,
  high: null,
  low: null,
  history: [],
  ...over,
});

const linkage = (items: InternationalSeries[], over: Partial<InternationalLinkage> = {}): InternationalLinkage => ({
  as_of: "2026-11-30",
  series: items,
  tsm_adr_premium: null,
  notice: [],
  notes: [],
  ...over,
});

const full = linkage([
  series("tx_night", { value: 39153, change: -197, change_pct: -0.5006, date: "2026-11-30", contract: "202612" }),
  series("nasdaq100", { value: 26726.39, change: 679.49, change_pct: 2.61 }),
  series("sp500", { value: 7182.78, change: -18.31, change_pct: -0.25, date: "2026-11-25", stale: true }),
  series("vix", { value: 23.81, change: -2.99, change_pct: -11.16 }),
  series("usdtwd", { value: 32.935, change: 0.02, change_pct: 0.06, unit: "台幣/美元" }),
]);

describe("internationalHeadlines", () => {
  const rows = internationalHeadlines(full);
  const byKey = Object.fromEntries(rows.map((row) => [row.key, row]));

  it("lists the night sessions first, then the previous US close, then the rate", () => {
    expect(rows.map((row) => row.key)).toEqual([
      "tx_night",
      "tsmc_night",
      "sox_night",
      "ndx_night",
      "spx_night",
      "dji_night",
      "vix",
      "nasdaq100",
      "sp500",
      "usdtwd",
    ]);
  });

  it("labels the US closes as the previous trading day's and the futures as TAIFEX's", () => {
    expect(byKey.nasdaq100.label).toBe("那斯達克 100（前一交易日收盤）");
    expect(byKey.sp500.label).toBe("S&P 500（前一交易日收盤）");
    expect(byKey.vix.label).toContain("前一交易日收盤");
    expect(byKey.ndx_night.label).toBe("那斯達克100期貨夜盤（期交所）");
    expect(byKey.sox_night.label).toBe("費半期貨夜盤（期交所）");
    expect(byKey.tsmc_night.label).toBe("台積電期貨夜盤");
  });

  it("marks thin night sessions, shows the TSMC futures against 2330, and says no-trade", () => {
    const night = internationalHeadlines(
      linkage([
        series("spx_night", { value: 7245, change: -7.5, change_pct: -0.1, thin: true, date: "2026-11-27" }),
        series("tsmc_night", { value: 2168, change: 9, change_pct: 0.42, vs_spot_pct: 0.37, date: "2026-11-27" }),
        series("sox_night", { value: null, change: null, change_pct: null, no_trade: true, date: "2026-11-27" }),
      ]),
    );
    const by = Object.fromEntries(night.map((row) => [row.key, row]));
    expect(by.spx_night.thin).toBe(true);
    expect(by.tsmc_night.thin).toBe(false);
    expect(by.tsmc_night.note).toContain("對 2330 收盤 +0.37%");
    expect(by.sox_night).toMatchObject({ value: "—", note: "夜盤無成交・屬 11/27 交易日" });
  });

  it("formats value, signed change and its own data date; up is up, down is down", () => {
    expect(byKey.tx_night.value).toBe("39,153");
    expect(byKey.tx_night.tone).toBe("down");
    expect(byKey.tx_night.note).toContain("−197（−0.50%）");
    expect(byKey.tx_night.note).toContain("近月 202612");
    expect(byKey.tx_night.note).toContain("屬 11/30 交易日");
    expect(byKey.nasdaq100.tone).toBe("up");
    expect(byKey.nasdaq100.note).toContain("+679.49（+2.61%）");
    expect(byKey.usdtwd.value).toBe("32.935");
  });

  it("marks a stale series with a hint and the stale flag", () => {
    expect(byKey.sp500.stale).toBe(true);
    expect(byKey.sp500.note).toContain("資料日 11/25");
    expect(byKey.sp500.note).toContain("可能過期");
    expect(byKey.vix.stale).toBe(false);
  });

  it("a missing series is a dash with its own note, never 0 or NaN", () => {
    const sparse = internationalHeadlines(linkage([series("vix")]));
    const night = sparse.find((row) => row.key === "tx_night");
    expect(night).toMatchObject({ value: "—", tone: "flat", note: "尚無資料" });
    expect(sparse).toHaveLength(10);
  });

  it("tolerates an API that omits fields (frontend newer than the API)", () => {
    const bare = { key: "vix", value: 20 } as unknown as InternationalSeries;
    const rows3 = internationalHeadlines({ series: [bare] } as unknown as InternationalLinkage);
    const night = rows3[0];
    const vix = rows3.find((row) => row.key === "vix")!;
    expect(night.value).toBe("—");
    expect(vix.value).toBe("20.00");
    expect(vix.tone).toBe("flat");
    expect(vix.note).toBe("");
    expect(internationalHeadlines(null)).toHaveLength(10);
    expect(internationalHeadlines(undefined).every((row) => row.value === "—")).toBe(true);
  });

  it("a null or non-finite value renders as a dash", () => {
    const rows2 = internationalHeadlines(linkage([series("vix", { value: null }), series("sp500", { value: Number.NaN })]));
    expect(rows2.find((row) => row.key === "vix")?.value).toBe("—");
    expect(rows2.find((row) => row.key === "sp500")?.value).toBe("—");
  });

  it("a change of zero is flat and keeps its percent", () => {
    const flat = internationalHeadlines(linkage([series("tx_night", { value: 39492, change: 0, change_pct: 0 })]));
    expect(flat[0].tone).toBe("flat");
    expect(flat[0].note).toContain("0（0.00%）");
  });

  it("shows the TSM ADR and its premium only when the API provides them", () => {
    expect(rows.some((row) => row.key === "adr_premium" || row.key === "tsm_adr")).toBe(false);
    const withAdr = internationalHeadlines(
      linkage([series("tsm_adr", { value: 200, change: 3, change_pct: 1.5, unit: "美元" }), series("usdtwd", { value: 32.5 })], {
        tsm_adr_premium: {
          premium_pct: 8.3333,
          adr_usd: 200,
          adr_date: "2026-11-27",
          usdtwd: 32.5,
          usdtwd_date: "2026-11-27",
          close_2330: 1200,
          close_2330_date: "2026-11-27",
          shares_per_adr: 5,
        },
      }),
    );
    const keys = withAdr.map((row) => row.key);
    expect(keys.indexOf("tsm_adr")).toBeLessThan(keys.indexOf("adr_premium"));
    const premium = withAdr.find((row) => row.key === "adr_premium");
    expect(premium?.value).toBe("+8.33%");
    expect(premium?.tone).toBe("up");
    expect(premium?.note).toContain("÷ 5");
  });
});

describe("internationalFootnote", () => {
  it("says what is deliberately missing and what stale means", () => {
    const text = internationalFootnote(full);
    expect(text).toContain("費城半導體");
    expect(text).toContain("可能過期");
    expect(internationalFootnote(linkage([series("spx_night", { thin: true })]))).toContain("成交稀少");
  });
  it("is quiet when the ADR is covered and nothing is stale", () => {
    expect(internationalFootnote(linkage([series("tsm_adr")]))).toBeNull();
    expect(internationalFootnote(null)).toBeNull();
  });
});

describe("international card body", () => {
  const html = (node: React.ReactElement) => renderToStaticMarkup(node);

  it("renders every row with its data date and the stale hint", () => {
    const out = html(<InternationalBody data={full} />);
    for (const label of ["台指期夜盤", "那斯達克 100（前一交易日收盤）", "S&amp;P 500（前一交易日收盤）", "美元/台幣"]) {
      expect(out).toContain(label);
    }
    expect(out).toContain("屬 11/30 交易日");
    expect(out).toContain("資料日 11/25");
    expect(out).toContain("可能過期");
    expect(out).toContain("is-stale");
    expect(out).toContain("text-up");
    expect(out).toContain("text-down");
    expect(out).not.toContain("NaN");
  });

  it("renders 「成交稀少」 beside a thin night value and 「夜盤無成交」 for a night without a trade", () => {
    const out = html(
      <InternationalBody
        data={linkage([
          series("spx_night", { value: 7245, change: -7.5, change_pct: -0.1, thin: true }),
          series("sox_night", { value: null, no_trade: true }),
        ])}
      />,
    );
    expect(out).toContain("成交稀少");
    expect(out).toContain("夜盤無成交");
    expect(out.match(/成交稀少/g)?.length).toBe(2); // the value tag and the footnote
    expect(html(<InternationalBody data={full} />)).not.toContain('class="today-thin"');
  });

  it("no data yet: a plain notice instead of five dashes", () => {
    const out = html(<InternationalBody data={linkage([])} />);
    expect(out).toContain("尚未就緒");
    expect(out).not.toContain("today-headlines");
  });

  it("partial data keeps the missing rows as dashes", () => {
    const out = html(<InternationalBody data={linkage([series("vix")])} />);
    expect(out).toContain("尚無資料");
    expect(out).toContain("—");
  });
});
