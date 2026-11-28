"""Crowd layer (群眾面): PTT Stock board posts, per-fetch observations, run log, block state.

No author and no post body are stored. ``social_posts.title`` is a truncated title that the
retention job clears; the row (category, date, symbols, counts) stays. Counts change after
first sight, so every fetch that shows a change is a new row in ``social_post_observations``
(point in time: an as-of read uses the newest observation with ``available_at <= cutoff``).

Chained after 0029 in this branch; the integrator re-chains it behind the other branches.
"""

import sqlalchemy as sa
from alembic import op

revision = "0031_social_attention"
down_revision = "0029_international_linkage"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "social_posts",
        sa.Column("post_id", sa.String(16), primary_key=True),
        sa.Column("board", sa.String(24), nullable=False),
        sa.Column("category", sa.String(8), nullable=False),
        sa.Column("title", sa.String(120)),
        sa.Column("is_reply", sa.Boolean, nullable=False),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("post_date", sa.Date, nullable=False),
        sa.Column("fetch_key", sa.String(24)),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_social_posts_date", "social_posts", ["board", "post_date"])
    op.create_index("ix_social_posts_posted", "social_posts", ["posted_at"])
    op.create_table(
        "social_post_symbols",
        sa.Column(
            "post_id",
            sa.String(16),
            sa.ForeignKey("social_posts.post_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("symbol", sa.String(16), primary_key=True),
    )
    op.create_index("ix_social_post_symbols_symbol", "social_post_symbols", ["symbol"])
    op.create_table(
        "social_post_observations",
        sa.Column(
            "post_id",
            sa.String(16),
            sa.ForeignKey("social_posts.post_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("available_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("net_pushes", sa.Integer),
        sa.Column("pushes", sa.Integer),
        sa.Column("boos", sa.Integer),
        sa.Column("arrows", sa.Integer),
    )
    op.create_table(
        "social_runs",
        sa.Column("source", sa.String(16), primary_key=True),
        sa.Column("slot", sa.String(20), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ok", sa.Boolean, nullable=False),
        sa.Column("pages", sa.Integer, nullable=False),
        sa.Column("new_posts", sa.Integer, nullable=False),
        sa.Column("matched", sa.Integer, nullable=False),
        sa.Column("requests", sa.Integer, nullable=False),
        sa.Column("blocked", sa.Boolean, nullable=False),
        sa.Column("note", sa.String(200)),
    )
    op.create_index("ix_social_runs_finished", "social_runs", ["source", "finished_at"])
    op.create_table(
        "social_state",
        sa.Column("source", sa.String(16), primary_key=True),
        sa.Column("blocked_until", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("social_state")
    op.drop_index("ix_social_runs_finished", table_name="social_runs")
    op.drop_table("social_runs")
    op.drop_table("social_post_observations")
    op.drop_index("ix_social_post_symbols_symbol", table_name="social_post_symbols")
    op.drop_table("social_post_symbols")
    op.drop_index("ix_social_posts_posted", table_name="social_posts")
    op.drop_index("ix_social_posts_date", table_name="social_posts")
    op.drop_table("social_posts")
