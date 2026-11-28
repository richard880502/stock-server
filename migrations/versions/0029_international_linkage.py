"""International linkage data: TX night session, US closes, USD/TWD (one long table).

Chained after 0027 in this branch; the integrator re-chains it behind the other branches.
"""

import sqlalchemy as sa
from alembic import op

revision = "0029_international_linkage"
down_revision = "0027_paper_transfers"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "international_daily",
        sa.Column("series", sa.String(16), nullable=False),
        sa.Column("trade_date", sa.Date, nullable=False),
        sa.Column("close", sa.Numeric(18, 6), nullable=False),
        sa.Column("open", sa.Numeric(18, 6)),
        sa.Column("high", sa.Numeric(18, 6)),
        sa.Column("low", sa.Numeric(18, 6)),
        sa.Column("reference_price", sa.Numeric(18, 6)),
        sa.Column("contract", sa.String(16)),
        sa.Column("volume", sa.BigInteger),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("series", "trade_date"),
    )
    op.create_index(
        "ix_international_daily_available", "international_daily", ["series", "available_at"]
    )


def downgrade():
    op.drop_index("ix_international_daily_available", table_name="international_daily")
    op.drop_table("international_daily")
