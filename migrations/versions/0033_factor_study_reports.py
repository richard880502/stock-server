"""Stored factor study reports (the screener's "因子成效").

One row per run: the whole report as JSONB. A batch job in the sync worker writes it, the
API reads the newest one for the current screener version.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033_factor_study_reports"
down_revision: str | None = "0032_ai_advice"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "factor_study_reports",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("as_of", sa.Date, nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", postgresql.JSONB, nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_factor_study_reports_version_as_of",
        "factor_study_reports",
        ["version", sa.text("as_of DESC"), sa.text("computed_at DESC")],
    )


def downgrade() -> None:
    op.drop_table("factor_study_reports")
