"""Odd-lot (盤中零股) paper orders: ``unit`` and ``shares`` on orders and proposals, ``unit``
on fills.

Existing orders are board lots: ``unit='lot'``, ``shares = lots * 1000``; existing fills are
board-lot fills (``unit='lot'``). The CHECKs keep the order columns consistent (a board-lot
order is whole lots; an odd-lot order is 1..999 shares, limit type, zero lots), which
replaces the old ``lots > 0``. A fill stores its order's unit so the same-day rules
(odd-lot buys are never day-traded) never have to guess it from the share count.

Downgrade refuses while any odd-lot order exists: older code cannot represent them, and
deleting them (with their fills and cash-ledger rows) would leave dividends and equity
snapshots computed from those holdings inconsistent. Reset or archive the affected accounts
first. With none it drops the columns and constraints; odd-lot proposals (suggestions that
were never placed) lose their order sizing.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028_paper_odd_lots"
down_revision: str | None = "0027_paper_transfers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DOWNGRADE_REFUSED = (
    "存在零股委託，無法降版；請先重設或封存相關帳戶 / "
    "Odd-lot paper orders exist; cannot downgrade below 0028_paper_odd_lots. "
    "Reset or archive the affected accounts first."
)


def upgrade() -> None:
    op.add_column(
        "paper_orders",
        sa.Column("unit", sa.String(4), nullable=False, server_default=sa.text("'lot'")),
    )
    op.add_column("paper_orders", sa.Column("shares", sa.Integer(), nullable=True))
    op.execute("UPDATE paper_orders SET shares = lots * 1000")
    op.alter_column("paper_orders", "shares", nullable=False)
    op.drop_constraint("ck_paper_orders_lots", "paper_orders", type_="check")
    op.create_check_constraint("ck_paper_orders_unit", "paper_orders", "unit IN ('lot','odd')")
    op.create_check_constraint(
        "ck_paper_orders_unit_shares",
        "paper_orders",
        "(unit = 'lot' AND lots >= 1 AND shares = lots * 1000)"
        " OR (unit = 'odd' AND lots = 0 AND shares BETWEEN 1 AND 999"
        " AND order_type = 'limit')",
    )
    op.add_column(
        "paper_fills",
        sa.Column("unit", sa.String(4), nullable=False, server_default=sa.text("'lot'")),
    )
    op.create_check_constraint("ck_paper_fills_unit", "paper_fills", "unit IN ('lot','odd')")
    op.add_column("paper_proposals", sa.Column("unit", sa.String(4), nullable=True))
    op.add_column("paper_proposals", sa.Column("shares", sa.Integer(), nullable=True))
    op.execute(
        "UPDATE paper_proposals SET unit = 'lot', shares = lots * 1000 WHERE lots IS NOT NULL"
    )


def downgrade() -> None:
    odd = op.get_bind().execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM paper_orders WHERE unit = 'odd')")
    )
    if odd.scalar():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.execute(
        "UPDATE paper_proposals SET side = NULL, limit_price = NULL, lots = NULL WHERE unit = 'odd'"
    )
    op.drop_column("paper_proposals", "shares")
    op.drop_column("paper_proposals", "unit")
    op.drop_constraint("ck_paper_fills_unit", "paper_fills", type_="check")
    op.drop_column("paper_fills", "unit")
    op.drop_constraint("ck_paper_orders_unit_shares", "paper_orders", type_="check")
    op.drop_constraint("ck_paper_orders_unit", "paper_orders", type_="check")
    op.create_check_constraint("ck_paper_orders_lots", "paper_orders", "lots > 0")
    op.drop_column("paper_orders", "shares")
    op.drop_column("paper_orders", "unit")
