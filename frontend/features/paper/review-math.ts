import type { ReviewPosition, ReviewSeverity } from "@/lib/api/paper-review";

export const SEVERITY_LABEL: Record<ReviewSeverity, string> = {
  action: "已觸及",
  watch: "接近或變化",
  info: "資訊",
};

/** Lower sorts first. */
export const SEVERITY_ORDER: Record<ReviewSeverity, number> = { action: 0, watch: 1, info: 2 };

export const isSeverity = (value: unknown): value is ReviewSeverity =>
  value === "action" || value === "watch" || value === "info";

/** The API already sorts; sort again defensively (most urgent, then larger weight). */
export function sortPositions(positions: ReviewPosition[]): ReviewPosition[] {
  const rank = (p: ReviewPosition) => (p.severity && isSeverity(p.severity) ? SEVERITY_ORDER[p.severity] : 3);
  return [...positions].sort((a, b) => rank(a) - rank(b) || b.weight_pct - a.weight_pct || a.symbol.localeCompare(b.symbol));
}

/** Holdings that deserve the top list (需要處理 / 留意) versus the folded rest. */
export function splitPositions(positions: ReviewPosition[]): { attention: ReviewPosition[]; rest: ReviewPosition[] } {
  const sorted = sortPositions(positions);
  return {
    attention: sorted.filter((p) => p.severity === "action" || p.severity === "watch"),
    rest: sorted.filter((p) => p.severity !== "action" && p.severity !== "watch"),
  };
}

/**
 * A number that changes when the account's holdings or realised result change, taken from the
 * account detail the page already polls. The matching engine fills orders without the page
 * placing anything, so an order counter alone would leave the review and performance cards
 * stale until a reload. Mixed with `orders` (the page's own counter) into one 32-bit number.
 */
export function refreshKey(
  detail: { cash: number; realized_pnl: number; positions: { symbol: string; shares: number }[] } | null | undefined,
  orders: number,
): number {
  const text = `${orders}|${detail ? `${detail.cash}|${detail.realized_pnl}|${detail.positions.map((p) => `${p.symbol}:${p.shares}`).join(",")}` : ""}`;
  let hash = 0;
  for (let i = 0; i < text.length; i += 1) hash = (Math.imul(hash, 31) + text.charCodeAt(i)) | 0;
  return hash;
}

/** "12/04" from an ISO date. */
export function shortDate(iso: string): string {
  const [, month, day] = iso.split("-");
  return month && day ? `${month}/${day}` : iso;
}

/** What the stop / target distances mean, in one phrase ("停損 −1.0% · 目標 +22.4%"), or null. */
export function levelsText(p: Pick<ReviewPosition, "stop_distance_pct" | "target_distance_pct">): string | null {
  const parts: string[] = [];
  if (p.stop_distance_pct != null) parts.push(`停損距現價 ${signed(p.stop_distance_pct)}%`);
  if (p.target_distance_pct != null) parts.push(`目標距現價 ${signed(p.target_distance_pct)}%`);
  return parts.length ? parts.join(" · ") : null;
}

const signed = (value: number) => `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toFixed(1)}`;
