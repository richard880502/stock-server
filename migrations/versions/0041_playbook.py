"""Playbook (進出場建議): daily payloads, the three books of trades, historical statistics,
users' holding marks and cached debates.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0041_playbook"
down_revision: str | None = "0040_factor_study_incremental"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "playbook_days",
        sa.Column("rulebook_id", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("trading_date", sa.Date, nullable=False),
        sa.Column("review_date", sa.Date, nullable=True),
        sa.Column("data_complete", sa.Boolean, nullable=False),
        sa.Column("payload", postgresql.JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("rulebook_id", "version", "trading_date"),
    )
    op.create_table(
        "playbook_trades",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rulebook_id", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("setup", sa.String(32), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("review_date", sa.Date, nullable=False),
        sa.Column("book", sa.String(8), nullable=False),
        sa.Column("state", sa.String(8), nullable=False),
        sa.Column("signal_date", sa.Date, nullable=True),
        sa.Column("entry_date", sa.Date, nullable=True),
        sa.Column("entry_close", sa.Float, nullable=True),
        sa.Column("exit_date", sa.Date, nullable=True),
        sa.Column("exit_close", sa.Float, nullable=True),
        sa.Column("exit_reason", sa.String(32), nullable=True),
        sa.Column("net_return_pct", sa.Float, nullable=True),
        sa.Column("baseline_pct", sa.Float, nullable=True),
        sa.Column("index_return_pct", sa.Float, nullable=True),
        sa.Column("mae_pct", sa.Float, nullable=True),
        sa.Column("sessions", sa.Integer, nullable=False),
        sa.Column("note", sa.Text, nullable=True),
        sa.Column("rulebook", postgresql.JSONB, nullable=False),
        sa.Column("evidence", postgresql.JSONB, nullable=False),
        sa.Column("promised_odds", postgresql.JSONB, nullable=True),
        sa.Column("progress", postgresql.JSONB, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "rulebook_id",
            "version",
            "setup",
            "symbol",
            "review_date",
            "book",
            name="uq_playbook_trades_key",
        ),
    )
    op.create_index("ix_playbook_trades_review", "playbook_trades", ["review_date"])
    op.create_index("ix_playbook_trades_state", "playbook_trades", ["state"])
    op.create_index("ix_playbook_trades_symbol", "playbook_trades", ["symbol"])
    op.create_table(
        "playbook_stats",
        sa.Column("rulebook_id", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("spec_hash", sa.String(64), nullable=False),
        sa.Column("batch", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("stats_version", sa.Integer, nullable=False),
        sa.Column("payload", postgresql.JSONB, nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seconds", sa.Float, nullable=False),
        sa.PrimaryKeyConstraint("rulebook_id", "version", "spec_hash", "batch", "stats_version"),
    )
    op.create_table(
        "playbook_holdings",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("entry_date", sa.Date, nullable=False),
        sa.Column("cost_price", sa.Float, nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "symbol"),
    )
    op.create_table(
        "playbook_debates",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("as_of", sa.Date, nullable=False),
        sa.Column("evidence_hash", sa.String(64), nullable=False),
        sa.Column("prompt_version", sa.String(48), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("payload", postgresql.JSONB, nullable=True),
        sa.Column("tokens", postgresql.JSONB, nullable=True),
        sa.Column("seconds", sa.Float, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text, nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "symbol",
            "as_of",
            "evidence_hash",
            "prompt_version",
            "model",
            name="uq_playbook_debates_key",
        ),
    )


def downgrade() -> None:
    op.drop_table("playbook_debates")
    op.drop_table("playbook_holdings")
    op.drop_table("playbook_stats")
    op.drop_table("playbook_trades")
    op.drop_table("playbook_days")
