"""A block-range index on ``minute_bars.minute`` so one day's bars can be found without
reading the whole month.

The primary key is ``(symbol_id, minute)``, which serves "one symbol over time" but not "every
symbol on one day". The data-health report asks the second question (how many bars arrived
today) and read the entire partition to answer it. Bars are appended in time order, so a
block-range index stays a few kilobytes and costs next to nothing on insert. Partitions
created later inherit it.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0036_minute_bars_minute_brin"
down_revision: str | None = "0035_strategy_lab"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "ix_minute_bars_minute_brin"


def upgrade() -> None:
    op.execute(
        f"CREATE INDEX IF NOT EXISTS {INDEX} ON minute_bars USING brin (minute) "
        "WITH (pages_per_range = 32, autosummarize = on)"
    )


def downgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {INDEX}")
