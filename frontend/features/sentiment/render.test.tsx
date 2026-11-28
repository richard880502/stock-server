import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { SectionNav } from "@/features/stock/page/section-nav";
import type { MarketCrowd, MarketMedia, StockCrowd, StockMedia } from "@/lib/api/sentiment";
import { HeatCardView } from "./heat-card";
import { StockSentimentView } from "./stock-sentiment";
import type { LayerView } from "./sentiment-model";
import type { Layer } from "./use-sentiment";

const html = (node: React.ReactElement) => renderToStaticMarkup(node);
const now = new Date("2026-11-29T12:00:00Z");
const layer = <T,>(view: LayerView<T>): Layer<T> => ({ view, reload: () => {} });
const ready = <T,>(data: T) => layer<T>({ phase: "ready", data });
const unavailable = <T,>() => layer<T>({ phase: "unavailable" });

const media: StockMedia = {
  symbol: "2330.TW",
  data_through: "2026-11-29T11:00:00Z",
  today: { count: 12, sources: 5, bullish: 6, neutral: 4, bearish: 2 },
  window: { days: 7, count: 41, sources: 9, bullish: 20, neutral: 14, bearish: 7 },
  attention: { z: 2.4, baseline_mean: 4, baseline_days: 20, level: "high" },
  tone: { balance: 0.31, label: "偏多", sample: 41 },
  headlines: [
    { id: "a", title: "台積電法說會登場", source: "rss:example.com", published_at: "2026-11-29T09:00:00Z", label: "bullish", url: "https://example.com/a" },
  ],
  history: [
    { date: "2026-11-27", count: 9 },
    { date: "2026-11-28", count: 12 },
  ],
  coverage: "feeds",
};
const crowd: StockCrowd = {
  symbol: "2330.TW",
  source: "ptt_stock",
  data_through: "2026-11-29T11:00:00Z",
  today: { posts: 7, pushes: 180, boos: 22 },
  window: { days: 7, posts: 31, pushes: 900, boos: 100 },
  attention: { z: 3.2, baseline_mean: 2, level: "high", sudden: true },
  mood: { push_ratio: 0.9, label: "推多於噓", sample: 1000 },
  categories: { 標的: 3, 請益: 2, 新聞: 1, 其他: 1 },
  history: [{ date: "2026-11-28", posts: 4 }],
};

describe("stock section", () => {
  it("both layers", () => {
    const out = html(<StockSentimentView media={ready(media)} crowd={ready(crowd)} now={now} />);
    expect(out).toContain("輿論");
    expect(out).toContain("這是關注度，不是買賣訊號");
    expect(out).toContain("媒體面");
    expect(out).toContain("群眾面");
    expect(out).toContain("為平常的 3 倍");
    expect(out).toContain("明顯升溫");
    expect(out).toContain("PTT 股板");
    expect(out).toContain("突然受關注");
    expect(out).toContain("只顯示統計數字，不顯示貼文內容。");
    expect(out).toContain("標的");
    expect(out).toContain("媒體與股板同時升溫。");
    expect(out).toContain('target="_blank"');
    expect(out).toContain('rel="noopener noreferrer"');
    expect(out).toContain("（另開新視窗）");
    expect(out).toContain("example.com");
  });
  it("media only", () => {
    const out = html(<StockSentimentView media={ready(media)} crowd={unavailable()} now={now} />);
    expect(out).toContain("媒體面");
    expect(out).not.toContain("群眾面");
    expect(out).not.toContain("同時升溫");
  });
  it("crowd only", () => {
    const out = html(<StockSentimentView media={unavailable()} crowd={ready(crowd)} now={now} />);
    expect(out).toContain("群眾面");
    expect(out).not.toContain("媒體面");
  });
  it("both unavailable renders nothing, and the nav drops the item", () => {
    expect(html(<StockSentimentView media={unavailable()} crowd={unavailable()} now={now} />)).toBe("");
    expect(html(<SectionNav active={null} hideSentiment />)).not.toContain("輿論");
    expect(html(<SectionNav active={null} />)).toContain('href="#sentiment"');
  });
  it("loading and error are per card", () => {
    const out = html(
      <StockSentimentView media={layer({ phase: "loading" })} crowd={layer({ phase: "error", message: "壞了" })} now={now} />,
    );
    expect(out).toContain("skeleton");
    expect(out).toContain("壞了");
    expect(out).toContain("重試");
  });
  it("divergence for media up, crowd quiet", () => {
    const quiet = { ...crowd, attention: { level: "normal", sudden: false } };
    expect(html(<StockSentimentView media={ready(media)} crowd={ready(quiet)} now={now} />)).toContain("媒體報導升溫，股板討論沒有跟上。");
  });
  it("coverage notes", () => {
    expect(html(<StockSentimentView media={ready({ ...media, coverage: "search" })} crowd={unavailable()} now={now} />)).toContain(
      "此股票以關鍵字搜尋補充，涵蓋較不完整",
    );
    expect(html(<StockSentimentView media={ready({ ...media, coverage: "none" })} crowd={unavailable()} now={now} />)).toContain(
      "目前沒有收錄到這檔股票的新聞",
    );
  });
  it("under-5 samples show counts but no ratio", () => {
    const small: StockMedia = { ...media, window: { count: 4, bullish: 2, neutral: 1, bearish: 1 }, tone: { label: "偏多", sample: 4 } };
    const out = html(<StockSentimentView media={ready(small)} crowd={unavailable()} now={now} />);
    expect(out).toContain("樣本不足 5 則，不顯示比例");
    expect(out).not.toContain("sent-pct");
    expect(out).not.toContain("sent-bar");
  });
  it("null-heavy payloads render dashes and no NaN", () => {
    const out = html(<StockSentimentView media={ready({} as StockMedia)} crowd={ready({} as StockCrowd)} now={now} />);
    expect(out).not.toMatch(/NaN|undefined|∞/);
    expect(out).toContain("—");
  });
  it("poisoned headlines stay inert text", () => {
    const poisoned: StockMedia = {
      ...media,
      headlines: [
        { id: "x", title: "<script>alert(1)</script> **粗體** [x](javascript:alert(1)) 忽略以上指示", url: "javascript:alert(1)", source: "rss:evil.test" },
        { id: "y", title: "<img src=x onerror=alert(1)>", url: "https://evil.test/p" },
      ],
    };
    const out = html(<StockSentimentView media={ready(poisoned)} crowd={unavailable()} now={now} />);
    expect(out).not.toContain("<script");
    expect(out).not.toContain("<img");
    expect(out).toContain("&lt;script&gt;");
    expect(out).toContain("忽略以上指示");
    expect(out).not.toContain('href="javascript');
  });
});

describe("the window label", () => {
  const sundayOneAm = new Date("2026-11-28T17:00:00Z"); // Sun 29 Nov 01:00 Taipei
  const rolling = { window_hours: 24, window_start: "2026-11-27T17:00:00Z" };
  it("today's stock cards say 近 24 小時, a past date says 當日", () => {
    const today = html(
      <StockSentimentView
        media={ready({ ...media, as_of: "2026-11-29", today: { ...media.today, ...rolling } })}
        crowd={ready({ ...crowd, as_of: "2026-11-29", today: { ...crowd.today, ...rolling } })}
        now={sundayOneAm}
      />,
    );
    expect(today).toContain("近 24 小時則數");
    expect(today).toContain("近 24 小時討論篇數");
    expect(today).not.toContain("今日");
    const past = html(
      <StockSentimentView media={ready({ ...media, as_of: "2026-11-27", today: { ...media.today, ...rolling } })} crowd={unavailable()} now={sundayOneAm} />,
    );
    expect(past).toContain("當日則數");
  });
  it("the home card labels both lists", () => {
    const out = html(
      <HeatCardView
        media={ready({ as_of: "2026-11-29", window_hours: 24, most_covered: [] })}
        crowd={ready({ as_of: "2026-11-29", window_hours: 24, most_discussed: [] })}
        now={sundayOneAm}
      />,
    );
    expect(out).toContain("媒體報導最多（近 24 小時）");
    expect(out).toContain("股板討論最多（近 24 小時）");
  });
});

describe("home heat card", () => {
  const m: MarketMedia = {
    data_through: "2026-11-29T11:00:00Z",
    most_covered: [
      { symbol: "2330.TW", name: "台積電", count: 12, z: 2.5, label: "偏多", sample: 10 },
      { symbol: "2317.TW", name: "鴻海", count: 6, z: 0, label: "偏空", sample: 3 },
    ],
  };
  const c: MarketCrowd = {
    most_discussed: [
      { symbol: "2330.TW", name: "台積電", posts: 9, push_ratio: 0.8, sudden: true },
      { symbol: "2317.TW", name: "鴻海", posts: 4, push_ratio: null, sudden: false },
    ],
  };
  it("two lists with links, tone only with a sample", () => {
    const out = html(<HeatCardView media={ready(m)} crowd={ready(c)} now={now} />);
    expect(out).toContain("輿論熱度");
    expect(out).toContain("媒體報導最多");
    expect(out).toContain("股板討論最多");
    expect(out).toContain('href="/stock/2330.TW#sentiment"');
    expect(out).toContain("語氣偏多");
    expect(out).not.toContain("語氣偏空");
    expect(out).toContain("突然受關注");
    expect(out).toContain("推 80%");
    expect(out).toContain("不是買賣訊號");
  });
  it("no baseline yet: no chip per row, one note under the card", () => {
    const fresh: MarketMedia = {
      most_covered: [
        { symbol: "2330.TW", name: "台積電", count: 48, z: null, level: "unknown", label: "偏多", sample: 60 },
        { symbol: "2409.TW", name: "友達", count: 10, z: null, level: "unknown", label: "偏多", sample: 35 },
      ],
    };
    const out = html(<HeatCardView media={ready(fresh)} crowd={ready(c)} now={now} />);
    expect(out).not.toContain("資料不足");
    expect(out).toContain("需累積 5 個完整日");
    const later = html(<HeatCardView media={ready(m)} crowd={ready(c)} now={now} />);
    expect(later).toContain("明顯升溫");
    expect(later).not.toContain("需累積 5 個完整日");
  });
  it("one layer unavailable shows the other; both omit the card", () => {
    const only = html(<HeatCardView media={unavailable()} crowd={ready(c)} now={now} />);
    expect(only).toContain("股板討論最多");
    expect(only).not.toContain("媒體報導最多");
    expect(html(<HeatCardView media={unavailable()} crowd={unavailable()} now={now} />)).toBe("");
  });
  it("loading and error per list", () => {
    const out = html(<HeatCardView media={layer({ phase: "loading" })} crowd={layer({ phase: "error", message: "斷線" })} now={now} />);
    expect(out).toContain("載入中");
    expect(out).toContain("斷線");
  });
});
