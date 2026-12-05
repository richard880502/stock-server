"""AI advice records and their measured outcomes (the "AI 成績單").

``ai_advice`` keeps each guide, debate and paper-trade proposal as it was given, with the
trimmed evidence the model saw. ``ai_advice_outcomes`` holds what the stock did over the next
5 / 20 / 60 sessions, written by a DB-only daily job. ``user_id`` is kept for ownership but is
set to NULL when the user goes; ``source_id`` has no foreign key on purpose (a proposal is
deleted with its account, the advice must stay).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0032_ai_advice"
down_revision: str | None = "0031_social_attention"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "ai_advice",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("channel", sa.String(8), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("as_of", sa.Date, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("judge_model", sa.String(128), nullable=True),
        sa.Column("prompt_version", sa.String(48), nullable=False),
        sa.Column("stance", sa.String(12), nullable=True),
        sa.Column("headline", sa.String(300), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("entry_price", sa.Float, nullable=True),
        sa.Column("stop_loss", sa.Float, nullable=True),
        sa.Column("take_profit", sa.Float, nullable=True),
        sa.Column("horizon_days", sa.Integer, nullable=True),
        sa.Column("confidence", sa.String(16), nullable=True),
        sa.Column("signal_action", sa.String(16), nullable=True),
        sa.Column("signal_score", sa.Float, nullable=True),
        sa.Column("regime", sa.String(16), nullable=True),
        sa.Column("data_sufficient", sa.Boolean, nullable=False),
        sa.Column("backdated", sa.Boolean, nullable=False),
        sa.Column("source_id", UUID, nullable=True),
        sa.Column("reference_close", sa.Float, nullable=True),
        sa.Column("evidence", postgresql.JSONB, nullable=True),
        sa.Column("evidence_bytes", sa.Integer, server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_ai_advice_as_of", "ai_advice", ["as_of"])
    op.create_index("ix_ai_advice_symbol_as_of", "ai_advice", ["symbol", "as_of"])
    op.create_index("ix_ai_advice_kind_created", "ai_advice", ["kind", "created_at"])

    op.create_table(
        "ai_advice_outcomes",
        sa.Column("advice_id", UUID, nullable=False),
        sa.Column("horizon", sa.Integer, nullable=False),
        sa.Column("final", sa.Boolean, nullable=False),
        sa.Column("sessions", sa.Integer, nullable=False),
        sa.Column("entry_date", sa.Date, nullable=False),
        sa.Column("entry_close", sa.Float, nullable=False),
        sa.Column("last_date", sa.Date, nullable=False),
        sa.Column("last_close", sa.Float, nullable=False),
        sa.Column("return_pct", sa.Float, nullable=False),
        sa.Column("benchmark_return_pct", sa.Float, nullable=True),
        sa.Column("excess_pct", sa.Float, nullable=True),
        sa.Column("max_gain_pct", sa.Float, nullable=False),
        sa.Column("max_drawdown_pct", sa.Float, nullable=False),
        sa.Column("hit_stop", sa.Boolean, nullable=True),
        sa.Column("hit_target", sa.Boolean, nullable=True),
        sa.Column("first_hit", sa.String(8), nullable=True),
        sa.Column("hit_date", sa.Date, nullable=True),
        sa.Column("corporate_action", sa.Boolean, nullable=False),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("advice_id", "horizon"),
        sa.ForeignKeyConstraint(["advice_id"], ["ai_advice.id"], ondelete="CASCADE"),
    )


def downgrade() -> None:
    op.drop_table("ai_advice_outcomes")
    op.drop_table("ai_advice")
