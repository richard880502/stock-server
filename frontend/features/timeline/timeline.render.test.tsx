import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { GroupView, TimelineBody } from "./timeline-card";
import { entry, linkedGroup, mediaGroup, official, timeline } from "./fixtures";

const html = (node: React.ReactElement) => renderToStaticMarkup(node);
const noop = () => {};

describe("GroupView", () => {
  it("shows a linked group together: label, lead time, both kinds of entry and the price", () => {
    const out = html(<GroupView group={linkedGroup()} />);
    expect(out).toContain("先見報");
    expect(out).toContain("第一則連結到的報導早於公告 30 小時");
    expect(out).toContain("公司公告");
    expect(out).toContain("媒體報導");
    expect(out).toContain("12/04 16:00"); // the announcement, Taipei time
    expect(out).toContain("12/03 10:00"); // the report
    expect(out).toContain("歸入 12/04 交易日");
    expect(out).toContain("庫藏股・偏正面");
    expect(out).toContain("12/03 當日");
    expect(out).toContain("+2.50%（大盤 +0.50%）");
    expect(out).toContain("後 5 個交易日");
    expect(out).toContain("（只有 2 個交易日）");
  });

  it("orders the entries by time and tells the two kinds apart", () => {
    const out = html(<GroupView group={linkedGroup()} />);
    expect(out.indexOf("台積電傳啟動庫藏股護盤")).toBeLessThan(out.indexOf("公告本公司董事會決議買回庫藏股"));
    expect(out).toContain("is-official");
    expect(out).toContain("is-media");
  });

  it("labels an announcement that came first", () => {
    const group = linkedGroup({ label: "official_first", label_text: "先公告", lead_hours: -24.5 });
    const out = html(<GroupView group={group} />);
    expect(out).toContain("先公告");
    expect(out).toContain("第一則連結到的報導晚於公告 24.5 小時");
  });

  it("links a media entry to the original, safely, and shows the publisher", () => {
    const out = html(<GroupView group={linkedGroup()} />);
    expect(out).toContain('href="https://news.example.com/a"');
    expect(out).toContain('rel="noopener noreferrer"');
    expect(out).toContain("news.example.com");
    const unsafe = linkedGroup({ media: [entry({ url: "javascript:alert(1)", title: "壞連結" })] });
    const bad = html(<GroupView group={unsafe} />);
    expect(bad).not.toContain("javascript:");
    expect(bad).toContain("壞連結");
  });

  it("escapes a headline and explains a replaced time", () => {
    const group = linkedGroup({ media: [entry({ title: "<img src=x onerror=alert(1)>", time_basis: "first_seen" })] });
    const out = html(<GroupView group={group} />);
    expect(out).not.toContain("<img src=x");
    expect(out).toContain("&lt;img");
    expect(out).toContain("首次看到的時間");
  });

  it("labels a clarification and a same-day report on their own terms", () => {
    const clarification = html(
      <GroupView group={linkedGroup({ label: "clarification", label_text: "澄清媒體報導", lead_hours: 13 })} />,
    );
    expect(clarification).toContain("澄清媒體報導");
    expect(clarification).toContain("回應媒體報導");
    expect(clarification).not.toContain("先見報");
    const sameDay = html(
      <GroupView group={linkedGroup({ label: "same_day", label_text: "同日", lead_hours: null, approximate: true })} />,
    );
    expect(sameDay).toContain("同日");
    expect(sameDay).toContain("無法判斷先後");
  });

  it("shows a stand-alone report with no label and no price", () => {
    const out = html(<GroupView group={mediaGroup(1)} />);
    expect(out).toContain("新聞 1");
    expect(out).not.toContain("先見報");
    expect(out).not.toContain("tl-price");
  });

  it("says plainly that a schedule row has no announcement time", () => {
    const group = linkedGroup({
      kind: "official_only",
      label: null,
      lead_hours: null,
      media: [],
      official: official({ event_kind: "ex_rights", time_basis: "first_seen", category: "dividend", polarity: "neutral" }),
    });
    expect(html(<GroupView group={group} />)).toContain("除權息預告沒有公告時間");
  });
});

describe("TimelineBody", () => {
  const many = Array.from({ length: 12 }, (_, index) => mediaGroup(index + 1));

  it("summarises the window in words", () => {
    const out = html(<TimelineBody data={timeline()} shown={6} onMore={noop} />);
    expect(out).toContain("近 60 天有 4 則重大訊息，其中 3 則找得到相關報導");
    expect(out).toContain("先見報 1 則、先公告 1 則");
    expect(out).toContain("中位數：第一則報導早於公告 12 小時（不含澄清、同日與時間不準的）");
    expect(out).toContain("PTT 股板每日發文");
    expect(out).toContain("12/02 3 篇");
  });

  it("counts clarifications and same-day groups apart and always carries the caveat", () => {
    const data = timeline({
      summary: { ...timeline().summary, clarification: 2, same_day: 1 },
    });
    const out = html(<TimelineBody data={data} shown={6} onMore={noop} />);
    expect(out).toContain("澄清媒體報導 2 則");
    expect(out).toContain("同日（先後不明）1 則");
    expect(out).toContain("看不出誰先知道什麼");
    expect(out).not.toContain("當時股價的反應");
  });

  it("collapses to the newest groups and offers show more", () => {
    const data = timeline({ groups: many, total_groups: 40 });
    const out = html(<TimelineBody data={data} shown={6} onMore={noop} />);
    expect(out).toContain("新聞 1");
    expect(out).toContain("新聞 6");
    expect(out).not.toContain("新聞 7<");
    expect(out).toContain("顯示更多（還有 34 組）");
    const all = html(<TimelineBody data={timeline({ groups: many, total_groups: 12 })} shown={12} onMore={noop} />);
    expect(all).not.toContain("顯示更多");
  });

  it("says so when there is nothing to list or no announcement", () => {
    const empty = html(
      <TimelineBody data={timeline({ groups: [], total_groups: 0, summary: { ...timeline().summary, official_events: 0 } })} shown={6} onMore={noop} />,
    );
    expect(empty).toContain("沒有這檔的重大訊息");
    expect(empty).toContain("沒有可列出的公告或報導");
  });

  it("keeps the notes on the page", () => {
    expect(html(<TimelineBody data={timeline()} shown={6} onMore={noop} />)).toContain("公告時間取自交易所重大訊息的發言時間");
  });
});
