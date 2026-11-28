"""Map a board post title to listed symbols, on top of the news matcher.

``match_symbols`` (``news_matching.py``) is the one matcher; this module only adds the
board's conventions:

- a title carrying a listed stock code (``[標的] 2330 台積電 ...``) is about *those codes*:
  names are not guessed on top of a code;
- a four-digit number that reads as a date (``1127`` = Nov 27 in ``[情報] 1127 上市外資買賣超排行``)
  counts as a code only when the stock's own name is also in the title;
- a title that names more than ``MAX_SYMBOLS_PER_POST`` stocks is a list or round-up (a
  ranking, a daily thread), not a discussion of any one of them: it is attributed to none and
  counts market-wide only.
"""

from __future__ import annotations

import re
import unicodedata

from quant_signal.application.news_matching import match_symbols
from quant_signal.application.ports import QuantRepository

MAX_SYMBOLS_PER_POST = 3
_MMDD = re.compile(r"(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])")


def _clean_name(raw: str | None) -> str:
    name = unicodedata.normalize("NFKC", raw or "").strip().replace("*", "")
    return re.sub(r"-?KY$", "", name)


def match_post_symbols(title: str, names: dict[str, str]) -> list[str]:
    """Listed symbols a post title is about (possibly none); see the module docstring."""
    text = unicodedata.normalize("NFKC", title)
    # Blank names switch name matching off, leaving only the code rules of match_symbols.
    found = match_symbols(title, dict.fromkeys(names, ""), aliases={})
    date_like = {
        symbol
        for symbol in found
        if _MMDD.fullmatch(symbol.split(".")[0])
        and not (_clean_name(names.get(symbol)) and _clean_name(names.get(symbol)) in text)
    }
    by_code = [symbol for symbol in found if symbol not in date_like]
    matched = by_code or [s for s in match_symbols(title, names) if s not in date_like]
    return matched if len(matched) <= MAX_SYMBOLS_PER_POST else []


async def load_market_names(repository: QuantRepository) -> dict[str, str]:
    """Every listed symbol with its name, from the newest market trading day."""
    dates = await repository.list_market_trading_dates(None, as_of=None, limit=1)
    if not dates:
        return {}
    rows = await repository.list_market_stock_days(dates, None)
    return {row.symbol: row.name for row in rows}
