import type { StockTimeline, TimelineEntry, TimelineGroup } from "@/lib/api/timeline";

export const entry = (overrides: Partial<TimelineEntry> = {}): TimelineEntry => ({
  key: "media:1",
  kind: "media",
  at: "2026-12-03T02:00:00Z",
  time_basis: "published",
  first_seen_at: "2026-12-03T02:30:00Z",
  session: "2026-12-03",
  title: "台積電傳啟動庫藏股護盤",
  source: "rss:news.example.com",
  url: "https://news.example.com/a",
  event_kind: null,
  category: null,
  polarity: null,
  date_only: false,
  approximate: false,
  ...overrides,
});

export const official = (overrides: Partial<TimelineEntry> = {}): TimelineEntry =>
  entry({
    key: "official:material:1",
    kind: "official",
    at: "2026-12-04T08:00:00Z",
    time_basis: "announced",
    session: "2026-12-04",
    title: "公告本公司董事會決議買回庫藏股",
    source: "重大訊息",
    url: null,
    event_kind: "material",
    category: "buyback",
    polarity: "positive",
    ...overrides,
  });

const price = {
  session: "2026-12-03",
  closed: false,
  session_return_pct: 2.5,
  market_session_pct: 0.5,
  before: { stock_pct: 1, market_pct: 0, excess_pct: 1, sessions: 3, expected: 3 },
  after: { stock_pct: -3, market_pct: -1, excess_pct: -2, sessions: 2, expected: 5 },
};

export const linkedGroup = (overrides: Partial<TimelineGroup> = {}): TimelineGroup => ({
  id: "official:material:1",
  kind: "linked",
  official: official(),
  media: [entry()],
  first_at: "2026-12-03T02:00:00Z",
  session: "2026-12-03",
  label: "media_first",
  label_text: "先見報",
  lead_hours: 30,
  approximate: false,
  price,
  ...overrides,
});

export const mediaGroup = (n: number): TimelineGroup => ({
  id: `media:${n}`,
  kind: "media_only",
  official: null,
  media: [entry({ key: `media:${n}`, title: `新聞 ${n}`, url: `https://news.example.com/${n}` })],
  first_at: "2026-12-02T02:00:00Z",
  session: "2026-12-02",
  label: null,
  label_text: null,
  lead_hours: null,
  approximate: false,
  price: null,
});

export const timeline = (overrides: Partial<StockTimeline> = {}): StockTimeline => ({
  symbol: "2330.TW",
  name: "台積電",
  as_of: "2026-12-05",
  days: 60,
  window_start: "2026-10-06",
  data_through: "2026-12-05T04:00:00Z",
  summary: {
    official_events: 4,
    with_media: 3,
    media_first: 1,
    official_first: 1,
    simultaneous: 1,
    clarification: 0,
    same_day: 0,
    approximate: 0,
    median_lead_hours: 12,
    media_items: 9,
    unlinked_media: 5,
  },
  scope: "all",
  total_groups: 3,
  groups: [linkedGroup()],
  crowd: [{ date: "2026-12-02", posts: 3 }],
  notes: ["公告時間取自交易所重大訊息的發言時間。"],
  ...overrides,
});
