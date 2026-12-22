"""Factor study: keep a sample date's stored snapshot across runs.

``definition`` is how the snapshot was built and ``inputs`` what its date could see; a run
reuses a stored day while both still hold. Rows stored before this have neither and are built
again once.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0038_factor_study_incremental"
down_revision: str | None = "0037_corporate_action_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("screener_panel_days", sa.Column("definition", sa.String(16), nullable=True))
    op.add_column("screener_panel_days", sa.Column("inputs", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("screener_panel_days", "inputs")
    op.drop_column("screener_panel_days", "definition")
