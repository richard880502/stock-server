"""Odd-lot (盤中零股) paper orders: ``unit`` and ``shares`` on orders and proposals.

Existing orders are board lots: ``unit='lot'``, ``shares = lots * 1000``. The CHECKs keep
the three columns consistent (a board-lot order is whole lots; an odd-lot order is 1..999
shares, limit type, zero lots), which replaces the old ``lots > 0``.

Downgrade DELETES every odd-lot order (older code cannot represent them; their fills and
cash-ledger rows cascade away with them, so the affected accounts' cash and positions
change) and clears the order sizing of odd-lot proposals.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028_paper_odd_lots"
down_revision: str | None = "0027_paper_transfers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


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
    op.add_column("paper_proposals", sa.Column("unit", sa.String(4), nullable=True))
    op.add_column("paper_proposals", sa.Column("shares", sa.Integer(), nullable=True))
    op.execute(
        "UPDATE paper_proposals SET unit = 'lot', shares = lots * 1000 WHERE lots IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DELETE FROM paper_orders WHERE unit = 'odd'")  # fills and ledger rows cascade
    op.execute(
        "UPDATE paper_proposals SET side = NULL, limit_price = NULL, lots = NULL WHERE unit = 'odd'"
    )
    op.drop_column("paper_proposals", "shares")
    op.drop_column("paper_proposals", "unit")
    op.drop_constraint("ck_paper_orders_unit_shares", "paper_orders", type_="check")
    op.drop_constraint("ck_paper_orders_unit", "paper_orders", type_="check")
    op.create_check_constraint("ck_paper_orders_lots", "paper_orders", "lots > 0")
    op.drop_column("paper_orders", "shares")
    op.drop_column("paper_orders", "unit")
