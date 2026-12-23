import type { HoldingState, PlaybookStatus } from "@/lib/api/playbook";
import type { WatchlistItem } from "@/lib/api/types";

export type SortKey = "added" | "day_change_pct" | "change_20d_pct" | "foreign_net_1d_lots" | "total_net_5d_lots" | "action";
export type Sort = { key: SortKey; dir: "desc" | "asc" };

export const DEFAULT_SORT: Sort = { key: "added", dir: "desc" };

/** Lower comes first: what a holder has to look at, then what can be entered, then the rest. */
const HOLDING_RANK: Record<HoldingState, number> = { exit: 0, watch: 2, hold: 3 };
const STATUS_RANK: Record<PlaybookStatus, number> = { enter: 1, wait: 4, avoid: 5, insufficient: 5, not_listed: 6 };
const NO_ACTION = STATUS_RANK.not_listed;

/** `statuses` are the stock's entries on today's lists; a holding outranks them. */
export function actionRank(holding: HoldingState | null | undefined, statuses: PlaybookStatus[]): number {
  if (holding) return HOLDING_RANK[holding];
  return Math.min(NO_ACTION, ...statuses.map((status) => STATUS_RANK[status]));
}

/** `ranks` (upper-case symbol to `actionRank`) is only read by the "action" sort. */
export function sortItems(items: WatchlistItem[], sort: Sort, ranks?: ReadonlyMap<string, number>): WatchlistItem[] {
  if (sort.key === "added") return items;
  if (sort.key === "action") {
    const rank = (item: WatchlistItem) => ranks?.get(item.symbol.toUpperCase()) ?? NO_ACTION;
    // Stable: equal ranks stay in the order added.
    return [...items].sort((a, b) => rank(a) - rank(b));
  }
  const key = sort.key;
  const sign = sort.dir === "desc" ? -1 : 1;
  // Missing values always sink to the bottom, whatever the direction.
  return [...items].sort((a, b) => {
    const av = a[key] ?? null;
    const bv = b[key] ?? null;
    if (av === null && bv === null) return 0;
    if (av === null) return 1;
    if (bv === null) return -1;
    return sign * (av - bv);
  });
}

/** Header click cycle: high → low, then low → high, then back to the order added. */
export function nextSort(current: Sort, key: SortKey): Sort {
  if (current.key !== key) return { key, dir: "desc" };
  // "Needs action first" has one direction only.
  if (key === "action") return DEFAULT_SORT;
  if (current.dir === "desc") return { key, dir: "asc" };
  return DEFAULT_SORT;
}

type ColumnKey = Exclude<SortKey, "added" | "action">;

const COLUMN_LABELS: Record<ColumnKey, string> = {
  day_change_pct: "當日漲跌",
  change_20d_pct: "20 日走勢",
  foreign_net_1d_lots: "外資 1 日",
  total_net_5d_lots: "三大法人 5 日",
};

export type SortOption = { value: string; label: string; sort: Sort };

/** Options for the card-layout sort `<select>` (the table headers are hidden there). */
export const SORT_OPTIONS: SortOption[] = [
  { value: "added", label: "加入順序", sort: DEFAULT_SORT },
  { value: "action", label: "有動作的優先", sort: { key: "action", dir: "desc" } },
  ...(Object.keys(COLUMN_LABELS) as ColumnKey[]).flatMap((key): SortOption[] => [
    { value: `${key}:desc`, label: `${COLUMN_LABELS[key]} 高→低`, sort: { key, dir: "desc" } },
    { value: `${key}:asc`, label: `${COLUMN_LABELS[key]} 低→高`, sort: { key, dir: "asc" } },
  ]),
];

export function sortToValue(sort: Sort): string {
  return sort.key === "added" || sort.key === "action" ? sort.key : `${sort.key}:${sort.dir}`;
}

/** Unknown values fall back to the order added. */
export function valueToSort(value: string): Sort {
  return SORT_OPTIONS.find((option) => option.value === value)?.sort ?? DEFAULT_SORT;
}
