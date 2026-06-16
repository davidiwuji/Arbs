# alembic/versions/001_initial_partitioned_odds.py
"""Initial schema: bookmaker, sport, league, market_type, match, odds_snapshot (partitioned)

Revision ID: 001
Revises:
Create Date: 2024-01-01 00:00:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # bookmaker
    # ------------------------------------------------------------------
    op.create_table(
        "bookmaker",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("display_name", sa.String(128), nullable=False),
        sa.Column("country_code", sa.String(2), nullable=False, server_default="NG"),
        sa.Column("base_url", sa.String(512), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("scraper_engine", sa.String(32), nullable=False, server_default="curl_cffi"),
        sa.Column("health_status", sa.String(16), nullable=False, server_default="unknown"),
        sa.Column("last_scraped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_bookmaker_slug", "bookmaker", ["slug"], unique=True)

    # Seed bookmakers
    op.execute("""
        INSERT INTO bookmaker (slug, display_name, base_url, scraper_engine) VALUES
        ('bet9ja',    'Bet9ja',        'https://web.bet9ja.com',              'playwright'),
        ('sportybet', 'SportyBet',     'https://www.sportybet.com/ng',        'websocket'),
        ('betking',   'BetKing',       'https://www.betking.com',             'curl_cffi'),
        ('1xbet',     '1xBet Nigeria', 'https://1xbet.ng',                    'playwright'),
        ('nairabet',  'NairaBet',      'https://www.nairabet.com',            'curl_cffi'),
        ('1win',      '1win',          'https://1win.ng',                     'websocket')
    """)

    # ------------------------------------------------------------------
    # sport
    # ------------------------------------------------------------------
    op.create_table(
        "sport",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("display_name", sa.String(128), nullable=False),
    )
    op.create_index("ix_sport_slug", "sport", ["slug"], unique=True)
    op.execute("""
        INSERT INTO sport (slug, display_name) VALUES
        ('football', 'Football'), ('basketball', 'Basketball'),
        ('tennis', 'Tennis'), ('cricket', 'Cricket')
    """)

    # ------------------------------------------------------------------
    # league
    # ------------------------------------------------------------------
    op.create_table(
        "league",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("sport_id", sa.Integer(), sa.ForeignKey("sport.id"), nullable=False),
        sa.Column("slug", sa.String(128), nullable=False),
        sa.Column("display_name", sa.String(256), nullable=False),
        sa.Column("country_code", sa.String(2), nullable=True),
    )
    op.create_unique_constraint("uq_league_sport_slug", "league", ["sport_id", "slug"])

    # ------------------------------------------------------------------
    # market_type
    # ------------------------------------------------------------------
    op.create_table(
        "market_type",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("display_name", sa.String(128), nullable=False),
        sa.Column("outcome_count", sa.Integer(), nullable=False, server_default="2"),
    )
    op.create_index("ix_market_type_slug", "market_type", ["slug"], unique=True)
    op.execute("""
        INSERT INTO market_type (slug, display_name, outcome_count) VALUES
        ('1x2',          '1X2 (Match Result)',      3),
        ('ou_2_5',       'Over/Under 2.5 Goals',    2),
        ('btts',         'Both Teams to Score',     2),
        ('asian_hcap',   'Asian Handicap',          2),
        ('double_chance','Double Chance',            3)
    """)

    # ------------------------------------------------------------------
    # match
    # ------------------------------------------------------------------
    op.create_table(
        "match",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("bookmaker_id", sa.Integer(), sa.ForeignKey("bookmaker.id"), nullable=False),
        sa.Column("league_id", sa.Integer(), sa.ForeignKey("league.id"), nullable=True),
        sa.Column("external_match_id", sa.String(256), nullable=False),
        sa.Column("home_team", sa.String(256), nullable=False),
        sa.Column("away_team", sa.String(256), nullable=False),
        sa.Column("match_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sport_slug", sa.String(64), nullable=False, server_default="football"),
        sa.Column("is_live", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_match_match_time", "match", ["match_time"])
    op.create_unique_constraint(
        "uq_match_bookie_external", "match", ["bookmaker_id", "external_match_id"]
    )

    # ------------------------------------------------------------------
    # odds_snapshot — native PostgreSQL range partitioning by timestamp
    #
    # We create the parent table manually via DDL (not via SQLAlchemy
    # create_all) because SQLAlchemy 2.x does not natively emit
    # PARTITION BY clauses. The ORM model maps to this table for
    # reads/writes; PostgreSQL routes rows to child partitions.
    # ------------------------------------------------------------------
    op.execute("""
        CREATE TABLE odds_snapshot (
            id               BIGSERIAL         NOT NULL,
            match_id         UUID              NOT NULL REFERENCES match(id),
            bookmaker_id     INTEGER           NOT NULL REFERENCES bookmaker(id),
            market_id        INTEGER           NOT NULL REFERENCES market_type(id),
            outcome          VARCHAR(64)       NOT NULL,
            decimal_odd      NUMERIC(8,3)      NOT NULL,
            implied_probability NUMERIC(10,6)  NOT NULL,
            is_active        BOOLEAN           NOT NULL DEFAULT TRUE,
            is_suspended     BOOLEAN           NOT NULL DEFAULT FALSE,
            is_void          BOOLEAN           NOT NULL DEFAULT FALSE,
            timestamp        TIMESTAMPTZ       NOT NULL DEFAULT NOW(),
            PRIMARY KEY (id, timestamp)
        ) PARTITION BY RANGE (timestamp)
    """)

    # Create monthly partitions for current year + next year
    # Add more via: scripts/add_partition.sql
    for year in (2024, 2025, 2026):
        for month in range(1, 13):
            next_month = month + 1 if month < 12 else 1
            next_year = year if month < 12 else year + 1
            partition_name = f"odds_snapshot_{year}_{month:02d}"
            op.execute(f"""
                CREATE TABLE {partition_name}
                PARTITION OF odds_snapshot
                FOR VALUES FROM ('{year}-{month:02d}-01')
                              TO ('{next_year}-{next_month:02d}-01')
            """)

    # ------------------------------------------------------------------
    # Indexes — CONCURRENTLY cannot run inside a transaction, so we use
    # standard CREATE INDEX here. Run CONCURRENTLY manually in prod.
    # ------------------------------------------------------------------
    op.execute("""
        CREATE INDEX idx_odds_match_time
        ON odds_snapshot (match_id, timestamp DESC)
    """)
    op.execute("""
        CREATE INDEX idx_odds_bookmaker_market
        ON odds_snapshot (bookmaker_id, market_id)
        WHERE is_active = true
    """)
    op.execute("""
        CREATE INDEX idx_odds_active_nonsuspended
        ON odds_snapshot (match_id, outcome, decimal_odd DESC)
        WHERE is_active = true AND is_suspended = false AND is_void = false
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS odds_snapshot CASCADE")
    op.drop_table("match")
    op.drop_table("market_type")
    op.drop_table("league")
    op.drop_table("sport")
    op.drop_table("bookmaker")
