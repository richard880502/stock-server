"""Daily closes of the market indices (TAIEX and the TPEx index).

The market observations only carry the official index from 2026-05 on, too short for a
one-year high or a 120-session average.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039_index_daily"
down_revision: str | None = "0037_corporate_action_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "index_daily"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("market", sa.String(length=8), primary_key=True),
        sa.Column("trading_date", sa.Date(), primary_key=True),
        sa.Column("close", sa.Float(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "fetched_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table(TABLE)
