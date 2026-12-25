"""規則追蹤帳戶: paper accounts that follow the playbook, and the orders made for them."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0042_playbook_paper"
down_revision: str | None = "0041_playbook"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("paper_accounts", sa.Column("follow", sa.String(48), nullable=True))
    op.create_index(
        "uq_paper_accounts_follow",
        "paper_accounts",
        ["follow"],
        unique=True,
        postgresql_where=sa.text("follow IS NOT NULL AND archived = false"),
    )
    op.create_index(
        "uq_paper_orders_playbook_note",
        "paper_orders",
        ["account_id", "epoch", "note"],
        unique=True,
        postgresql_where=sa.text("source = 'playbook'"),
    )
    op.create_table(
        "paper_playbook_orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("epoch", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("trade_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("side", sa.String(4), nullable=False),
        sa.Column("attempt", sa.Integer, nullable=False),
        sa.Column("unit", sa.String(4), nullable=False),
        sa.Column("shares", sa.Integer, nullable=False),
        sa.Column("session_date", sa.Date, nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["paper_accounts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["trade_id"], ["playbook_trades.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["order_id"], ["paper_orders.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "account_id",
            "epoch",
            "trade_id",
            "side",
            "attempt",
            "unit",
            name="uq_paper_playbook_orders_key",
        ),
        sa.UniqueConstraint("order_id", name="uq_paper_playbook_orders_order"),
        sa.CheckConstraint("side IN ('buy','sell')", name="ck_paper_playbook_orders_side"),
        sa.CheckConstraint("unit IN ('lot','odd')", name="ck_paper_playbook_orders_unit"),
        sa.CheckConstraint(
            "status IN ('placing','placed','skipped')", name="ck_paper_playbook_orders_status"
        ),
        sa.CheckConstraint(
            "shares > 0 OR (status = 'skipped' AND shares = 0)",
            name="ck_paper_playbook_orders_shares",
        ),
    )
    op.create_index(
        "ix_paper_playbook_orders_account", "paper_playbook_orders", ["account_id", "epoch"]
    )


def downgrade() -> None:
    op.drop_table("paper_playbook_orders")
    op.drop_index("uq_paper_orders_playbook_note", table_name="paper_orders")
    op.drop_index("uq_paper_accounts_follow", table_name="paper_accounts")
    op.drop_column("paper_accounts", "follow")
