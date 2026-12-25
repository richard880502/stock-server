"""What the 規則追蹤帳戶 have done so far, for the playbook's record page. Read only: the
accounts are created and traded by ``application/playbook_paper.py``."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime

from quant_signal.application.paper_market import account_start_date
from quant_signal.application.paper_ports import PaperRepository
from quant_signal.application.paper_trading import PaperService, site_paper_accounts
from quant_signal.domain.paper import AccountFollow, PaperAccountRecord
from quant_signal.domain.playbook_paper import PlaybookPaper, PlaybookPaperAccount
from quant_signal.settings import Settings


def _notes(slot_pct: float) -> list[str]:
    return [
        f"每筆訊號投入當時帳戶淨值的 {slot_pct:g}%，不借錢；現金不夠，"
        "或一股就超過這個金額時跳過不買。",
        "模擬帳戶在下一個交易日開盤前後成交（含滑價、手續費與證交稅）；"
        "進出場紀錄則用那一天的收盤價計算，所以兩邊的報酬不會一樣。",
        "「照大盤規則」只買大盤規則允許的訊號；「不看大盤（對照）」連大盤規則擋下的也照買。"
        "對照帳戶買進的若是被擋下的那一筆，不會因大盤轉弱而賣出，"
        "所以同一檔股票在兩個帳戶的賣出時點可能不同。",
        "帳戶開始前規則已經進場的部位不會補買；還在等進場的訊號會照買。"
        "這是模擬交易，不會送出任何真實委託。",
    ]


class PlaybookPaperReport:
    def __init__(
        self,
        repository: PaperRepository,
        settings: Settings,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.repo = repository
        self.settings = settings
        self.service = PaperService(
            repository,
            slippage_ticks=settings.paper_slippage_ticks,
            clock=clock,
            odd_min_commission=settings.paper_odd_lot_min_commission,
        )

    async def report(self) -> PlaybookPaper:
        settings = self.settings
        accounts: list[PlaybookPaperAccount] = []
        # Without paper trading nothing is ordered and there is no account page to open.
        enabled = settings.playbook_paper_enabled and settings.paper_trading_enabled
        if enabled:
            for account in await site_paper_accounts(self.repo):
                if (follow := AccountFollow.parse(account.follow)) is not None:
                    accounts.append(await self._account(account, follow))
        return PlaybookPaper(
            enabled=enabled,
            slot_pct=settings.playbook_paper_slot_pct,
            initial_cash=settings.playbook_paper_initial_cash,
            accounts=accounts,
            notes=_notes(settings.playbook_paper_slot_pct),
        )

    async def _account(
        self, account: PaperAccountRecord, follow: AccountFollow
    ) -> PlaybookPaperAccount:
        detail = await self.service.get_account(account.user_id, account.id)
        fills = await self.repo.list_paper_fills(account.id, epoch=account.epoch)
        rows = await self.repo.list_paper_playbook_orders(account.id, account.epoch)
        last = max((f.filled_at for f in fills), default=None)
        if last is not None and last.tzinfo is None:  # a store may return naive UTC
            last = last.replace(tzinfo=UTC)
        sides = Counter(f.side for f in fills)
        return PlaybookPaperAccount(
            id=account.id,
            name=account.name,
            mode=follow.mode,
            label=follow.label,
            started_at=account_start_date(account),
            equity=detail.equity,
            cash=detail.cash,
            cash_pct=round(detail.cash / detail.equity * 100, 2) if detail.equity > 0 else 0.0,
            total_return_pct=detail.total_return_pct,
            benchmark_return_pct=detail.benchmark.return_pct if detail.benchmark else None,
            positions=detail.positions_count,
            working_orders=detail.working_orders,
            last_fill_at=last,
            buys_filled=sides["buy"],
            sells_filled=sides["sell"],
            skipped=dict(Counter(r.reason or "" for r in rows if r.status == "skipped")),
        )
