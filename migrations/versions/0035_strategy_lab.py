"""Strategy lab (策略實驗室): the stored screener history and the strategy runs.

``screener_panel_days`` holds one compressed whole-market snapshot per factor-study sample date
(``batch`` is the id of the study report the day belongs to); a strategy backtest reads these
instead of rebuilding snapshots. ``strategy_runs`` is one row per attempted strategy: the
request, the model's proposal, the validated rules, the result and the verdict.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0035_strategy_lab"
down_revision: str | None = "0034_regulator_notices"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "screener_panel_days",
        sa.Column("batch", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trading_date", sa.Date, nullable=False),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("row_count", sa.Integer, nullable=False),
        sa.Column("payload", sa.LargeBinary, nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("batch", "trading_date"),
    )
    op.create_table(
        "strategy_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("goal", sa.Text, nullable=False),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("proposal", postgresql.JSONB, nullable=True),
        sa.Column("errors", postgresql.JSONB, nullable=False),
        sa.Column("spec", postgresql.JSONB, nullable=True),
        sa.Column("fingerprint", sa.String(64), nullable=True),
        sa.Column("panel_batch", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("result", postgresql.JSONB, nullable=True),
        sa.Column("verdict", postgresql.JSONB, nullable=True),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tried_before", sa.Integer, nullable=False),
        sa.Column("requeues", sa.Integer, nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_strategy_runs_user_created", "strategy_runs", ["user_id", sa.text("created_at DESC")]
    )
    op.create_index("ix_strategy_runs_fingerprint", "strategy_runs", ["fingerprint"])
    op.create_index("ix_strategy_runs_status_created", "strategy_runs", ["status", "created_at"])


def downgrade() -> None:
    op.drop_table("strategy_runs")
    op.drop_table("screener_panel_days")
