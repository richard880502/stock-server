"""Regulator notices (主管機關公告): the FSC's official RSS items, for display and counting.

Kept out of ``news_feed_items`` on purpose: that table is what the media aggregates, the
sentiment classifier and the AI evidence read, and these rows must reach none of them. One row
per ``(source, kind, external_id)``; ``first_seen_at`` is the point-in-time stamp and is never
rewritten. ``symbols`` holds the listed company a penalty's title names as the penalised party
(empty otherwise); ``symbols_matched_at`` is when that link was made, and no as-of read shows a
link made after its date.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0034_regulator_notices"
down_revision: str | None = "0033_factor_study_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "regulator_notices",
        sa.Column("id", sa.BigInteger, autoincrement=True, nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("external_id", sa.String(64), nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("url", sa.Text, nullable=False),
        sa.Column("published_on", sa.Date, nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "symbols",
            postgresql.ARRAY(sa.String(32)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("symbols_matched_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source", "kind", "external_id", name="uq_regulator_notice"),
    )
    op.create_index(
        "ix_regulator_notices_kind_published", "regulator_notices", ["kind", "published_on"]
    )
    op.create_index("ix_regulator_notices_published", "regulator_notices", ["published_on"])
    op.create_index("ix_regulator_notices_first_seen", "regulator_notices", ["first_seen_at"])
    op.create_index(
        "ix_regulator_notices_symbols",
        "regulator_notices",
        ["symbols"],
        postgresql_using="gin",
    )


def downgrade() -> None:
    op.drop_table("regulator_notices")
