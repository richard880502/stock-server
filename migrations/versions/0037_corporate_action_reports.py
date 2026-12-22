"""Keep each finished year's whole-market corporate-action report.

Adding a symbol needs the exchange's ex-right/ex-dividend reference prices since 2003 (TPEx:
2008), published per date range for the whole market. A finished year never changes, but the
only cache was in memory, so every restart downloaded two decades again.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0037_corporate_action_reports"
down_revision: str | None = "0036_minute_bars_minute_brin"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "corporate_action_reports"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("source", sa.String(length=64), primary_key=True),
        sa.Column("year", sa.SmallInteger(), primary_key=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "fetched_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table(TABLE)
