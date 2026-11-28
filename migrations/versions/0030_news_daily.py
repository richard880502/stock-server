"""Media layer (媒體面): whole-feed headlines, daily aggregate revisions, feed poll state.

Chained after 0029 in this branch; the integrator re-chains it behind the other branches.
"""

import sqlalchemy as sa
from alembic import op

revision = "0030_news_daily"
down_revision = "0029_international_linkage"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "news_feed_items",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("headline", sa.String(120), nullable=False),
        sa.Column("headline_hash", sa.String(40), nullable=False),
        sa.Column("url", sa.Text, nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sentiment_label", sa.String(16)),
        sa.Column("sentiment_score", sa.Float),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("classified_at", sa.DateTime(timezone=True)),
        # model answers for this headline that were missing or invalid (never a whole-call
        # outage): at 3 the row is left alone, and the backlog query skips it in SQL
        sa.Column("classify_failures", sa.Integer, nullable=False, server_default="0"),
        sa.UniqueConstraint("symbol", "url", "source", name="uq_news_feed_item"),
    )
    op.create_index(
        "ix_news_feed_items_symbol_published", "news_feed_items", ["symbol", "published_at"]
    )
    op.create_index("ix_news_feed_items_hash", "news_feed_items", ["headline_hash"])
    op.create_index("ix_news_feed_items_available", "news_feed_items", ["available_at"])
    op.create_index(
        "ix_news_feed_items_unlabelled",
        "news_feed_items",
        ["published_at"],
        postgresql_where=sa.text("sentiment_label IS NULL"),
    )
    op.create_index(
        "ix_news_feed_items_classified",
        "news_feed_items",
        ["classified_at"],
        postgresql_where=sa.text("classified_at IS NOT NULL"),
    )

    op.create_table(
        "news_daily",
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("count", sa.Integer, nullable=False),
        sa.Column("bullish", sa.Integer, nullable=False),
        sa.Column("neutral", sa.Integer, nullable=False),
        sa.Column("bearish", sa.Integer, nullable=False),
        sa.Column("unclassified", sa.Integer, nullable=False),
        sa.Column("sources", sa.Integer, nullable=False),
        sa.Column("source_keys", sa.Text, nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("symbol", "day", "revision"),
    )
    op.create_index("ix_news_daily_day_available", "news_daily", ["day", "available_at"])

    op.create_table(
        "news_feed_state",
        sa.Column("url", sa.String(300), primary_key=True),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_ok_at", sa.DateTime(timezone=True)),
        sa.Column("last_status", sa.String(16)),
        sa.Column("last_http", sa.Integer),
        sa.Column("last_items", sa.Integer, nullable=False),
        sa.Column("blocked_until", sa.DateTime(timezone=True)),
        sa.Column("etag", sa.String(200)),
        sa.Column("last_modified", sa.String(64)),
        sa.Column("requests_day", sa.Date),
        sa.Column("requests_count", sa.Integer, nullable=False),
        # first successful poll ever: media baselines only count full days after it
        sa.Column("first_ok_at", sa.DateTime(timezone=True)),
        # consecutive failed or refused polls, and the earliest next attempt they allow
        sa.Column("error_streak", sa.Integer, nullable=False, server_default="0"),
        sa.Column("retry_after", sa.DateTime(timezone=True)),
    )
    # the search-path rows get the same give-up counter as the feed rows
    op.add_column(
        "news_items",
        sa.Column("classify_failures", sa.Integer, nullable=False, server_default="0"),
    )


def downgrade():
    op.drop_column("news_items", "classify_failures")
    op.drop_table("news_feed_state")
    op.drop_index("ix_news_daily_day_available", table_name="news_daily")
    op.drop_table("news_daily")
    op.drop_index("ix_news_feed_items_classified", table_name="news_feed_items")
    op.drop_index("ix_news_feed_items_unlabelled", table_name="news_feed_items")
    op.drop_index("ix_news_feed_items_available", table_name="news_feed_items")
    op.drop_index("ix_news_feed_items_hash", table_name="news_feed_items")
    op.drop_index("ix_news_feed_items_symbol_published", table_name="news_feed_items")
    op.drop_table("news_feed_items")
