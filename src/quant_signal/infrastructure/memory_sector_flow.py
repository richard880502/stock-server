"""In-memory twin of ``db/sector_flow_repository.py`` (tests and demo mode).

Plain Python over the stored daily rows; the Postgres test compares the two on one fixture.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from quant_signal.application.sector_flow_ports import (
    ConcentrationRow,
    GroupWeekRow,
    HolderChangeRow,
    HolderChanges,
    MarketWeekRow,
    StockFlowRow,
)
from quant_signal.domain.models import MarketIndustry, MarketStockDay

TAIPEI = ZoneInfo("Asia/Taipei")


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _log_return(row: MarketStockDay) -> float | None:
    previous = row.close - row.change
    return math.log(row.close / previous) if row.close > 0 and previous > 0 else None


def _chained(rows: list[MarketStockDay]) -> float | None:
    logs = [value for row in rows if (value := _log_return(row)) is not None]
    return math.exp(sum(logs)) - 1 if logs else None


class MemorySectorFlowMixin:
    market_stock_days: dict[tuple[str, date, str], MarketStockDay]
    market_industries: dict[str, MarketIndustry]
    shareholding_rows: dict[tuple[str, Any], Any]

    def _flow_rows(self, start: date | None, end: date | None, known_by: datetime):
        return [
            row
            for row in self.market_stock_days.values()
            if (start is None or row.trading_date >= start)
            and (end is None or row.trading_date <= end)
            and row.available_at <= known_by
        ]

    async def sector_flow_weeks(
        self, *, end: date | None, known_by: datetime, limit: int
    ) -> list[date]:
        weeks = {_monday(row.trading_date) for row in self._flow_rows(None, end, known_by)}
        return sorted(weeks, reverse=True)[:limit]

    async def sector_flow_market(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> list[MarketWeekRow]:
        totals: dict[date, list[float]] = defaultdict(lambda: [0.0, 0.0])
        sessions: dict[date, set[date]] = defaultdict(set)
        by_market: dict[tuple[date, str], set[date]] = defaultdict(set)
        for row in self._flow_rows(start, end, known_by):
            week = _monday(row.trading_date)
            by_market[(week, row.market)].add(row.trading_date)
            totals[week][0] += row.turnover_value
            if row.symbol not in self.market_industries:
                totals[week][1] += row.turnover_value
            sessions[week].add(row.trading_date)
        return [
            MarketWeekRow(
                week,
                totals[week][0],
                totals[week][1],
                sorted(sessions[week]),
                sorted(by_market[(week, "TW")]),
                sorted(by_market[(week, "TWO")]),
            )
            for week in sorted(totals)
        ]

    async def sector_flow_groups(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> list[GroupWeekRow]:
        per_stock: dict[tuple[date, str], list[MarketStockDay]] = defaultdict(list)
        for row in self._flow_rows(start, end, known_by):
            if row.symbol in self.market_industries:
                per_stock[(_monday(row.trading_date), row.symbol)].append(row)
        grouped: dict[tuple[date, str], list[tuple[str, list[MarketStockDay]]]] = defaultdict(list)
        for (week, symbol), rows in per_stock.items():
            grouped[(week, self.market_industries[symbol].industry_code)].append((symbol, rows))
        out: list[GroupWeekRow] = []
        for (week, code), stocks in sorted(grouped.items()):
            returns = [
                (_chained(rows), sum(r.turnover_value for r in rows) / len(rows))
                for _, rows in stocks
            ]
            known = [(value * 100, weight) for value, weight in returns if value is not None]
            weight_sum = sum(weight for _, weight in known)
            every = [row for _, rows in stocks for row in rows]
            out.append(
                GroupWeekRow(
                    week_start=week,
                    code=code,
                    name=max(self.market_industries[s].industry_name for s, _ in stocks),
                    stock_count=len(stocks),
                    turnover_value=sum(r.turnover_value for r in every),
                    flow_turnover=sum(r.turnover_value for r in every if r.total_net is not None),
                    foreign_net_value=_sum_or_none(stocks, "foreign_net"),
                    trust_net_value=_sum_or_none(stocks, "trust_net"),
                    dealer_net_value=_sum_or_none(stocks, "dealer_net"),
                    total_net_value=_sum_or_none(stocks, "total_net"),
                    return_equal_pct=(
                        sum(value for value, _ in known) / len(known) if known else None
                    ),
                    return_weighted_pct=(
                        sum(value * weight for value, weight in known) / weight_sum
                        if weight_sum > 0
                        else None
                    ),
                )
            )
        return out

    async def sector_flow_classification_date(self) -> date | None:
        stamps = [item.available_at for item in self.market_industries.values()]
        return max(stamps).astimezone(TAIPEI).date() if stamps else None

    async def sector_flow_concentration(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> list[ConcentrationRow]:
        nets: dict[tuple[str, str], list[Any]] = {}
        for row in self._flow_rows(start, end, known_by):
            industry = self.market_industries.get(row.symbol)
            if industry is None or row.total_net is None:
                continue
            entry = nets.setdefault((industry.industry_code, row.symbol), [0.0, row.name])
            entry[0] += row.total_net * row.close
            entry[1] = max(entry[1], row.name)
        by_code: dict[str, list[tuple[float, str, str]]] = defaultdict(list)
        for (code, symbol), (net, name) in nets.items():
            by_code[code].append((abs(net), symbol, name))
        out: list[ConcentrationRow] = []
        for code, items in sorted(by_code.items()):
            gross = sum(size for size, _, _ in items)
            if gross <= 0:
                continue
            size, symbol, name = min(items, key=lambda item: (-item[0], item[1]))
            out.append(ConcentrationRow(code, symbol, name, size / gross))
        return out

    async def sector_flow_holders(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> HolderChanges:
        observed = [
            row
            for row in getattr(self, "shareholding_rows", {}).values()
            if row.data_date >= start
            and (end is None or row.data_date <= end)
            and row.available_at <= known_by
        ]
        dates = sorted({row.data_date for row in observed})
        by_symbol: dict[str, list[Any]] = defaultdict(list)
        for row in observed:
            by_symbol[row.symbol].append(row)
        newest_close: dict[str, float] = {}
        for row in sorted(self._flow_rows(start, end, known_by), key=lambda r: r.trading_date):
            newest_close[row.symbol] = row.close
        sums: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
        parts: dict[str, list[tuple[float, str, str]]] = defaultdict(list)
        names = {row.symbol: row.name for row in self._flow_rows(start, end, known_by)}
        for symbol, rows in by_symbol.items():
            rows.sort(key=lambda r: r.data_date)
            first, last = rows[0], rows[-1]
            industry = self.market_industries.get(symbol)
            close = newest_close.get(symbol)
            if industry is None or close is None or close <= 0 or last.data_date <= first.data_date:
                continue
            weight = last.total_shares * close
            bucket = sums[industry.industry_code]
            part = (last.pct_ge400 - first.pct_ge400) * weight
            bucket[0] += part
            bucket[1] += weight
            bucket[2] += 1
            parts[industry.industry_code].append((part, symbol, names.get(symbol, "")))
        return HolderChanges(
            weeks_available=len(dates),
            first_date=dates[0] if dates else None,
            last_date=dates[-1] if dates else None,
            groups=[
                _holder_row(code, total, weight, int(count), parts[code])
                for code, (total, weight, count) in sorted(sums.items())
                if weight > 0
            ],
        )

    async def sector_flow_stocks(
        self, *, code: str, start: date, end: date | None, known_by: datetime
    ) -> list[StockFlowRow]:
        per_stock: dict[str, list[MarketStockDay]] = defaultdict(list)
        for row in self._flow_rows(start, end, known_by):
            industry = self.market_industries.get(row.symbol)
            if industry is not None and industry.industry_code == code:
                per_stock[row.symbol].append(row)
        out: list[StockFlowRow] = []
        for symbol, rows in sorted(per_stock.items()):
            rows.sort(key=lambda r: r.trading_date)
            reported = [r for r in rows if r.total_net is not None]
            if not reported:
                continue
            ret = _chained(rows)
            out.append(
                StockFlowRow(
                    symbol=symbol,
                    name=max(r.name for r in rows),
                    market=max(r.market for r in rows),
                    close=rows[-1].close,
                    net_value=float(sum(r.total_net * r.close for r in reported)),
                    flow_turnover=sum(r.turnover_value for r in reported),
                    turnover_value=sum(r.turnover_value for r in rows),
                    return_pct=ret * 100 if ret is not None else None,
                )
            )
        return out


def _holder_row(
    code: str, total: float, weight: float, count: int, parts: list[tuple[float, str, str]]
) -> HolderChangeRow:
    gross = sum(abs(part) for part, _, _ in parts)
    top = min(parts, key=lambda item: (-abs(item[0]), item[1]))
    share = abs(top[0]) / gross if gross > 0 else None
    return HolderChangeRow(code, total / weight, count, top[1], top[2], share)


def _sum_or_none(stocks: list[tuple[str, list[MarketStockDay]]], field: str) -> float | None:
    values = [
        getattr(row, field) * row.close
        for _, rows in stocks
        for row in rows
        if getattr(row, field) is not None
    ]
    return float(sum(values)) if values else None
