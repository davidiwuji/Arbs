# db/models.py
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.base import Base


# ---------------------------------------------------------------------------
# Bookmaker
# ---------------------------------------------------------------------------

class Bookmaker(Base):
    __tablename__ = "bookmaker"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    country_code: Mapped[str] = mapped_column(String(2), nullable=False, default="NG")
    base_url: Mapped[str] = mapped_column(String(512), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    scraper_engine: Mapped[str] = mapped_column(
        String(32), nullable=False, default="curl_cffi"
    )  # "playwright" | "curl_cffi" | "websocket"
    health_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unknown"
    )  # "healthy" | "degraded" | "down" | "unknown"
    last_scraped_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    matches: Mapped[list["Match"]] = relationship(back_populates="bookmaker")
    snapshots: Mapped[list["OddsSnapshot"]] = relationship(back_populates="bookmaker")


# ---------------------------------------------------------------------------
# Sport / League
# ---------------------------------------------------------------------------

class Sport(Base):
    __tablename__ = "sport"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)

    leagues: Mapped[list["League"]] = relationship(back_populates="sport")


class League(Base):
    __tablename__ = "league"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sport_id: Mapped[int] = mapped_column(ForeignKey("sport.id"), nullable=False)
    slug: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    country_code: Mapped[str | None] = mapped_column(String(2), nullable=True)

    sport: Mapped[Sport] = relationship(back_populates="leagues")
    matches: Mapped[list["Match"]] = relationship(back_populates="league")

    __table_args__ = (UniqueConstraint("sport_id", "slug", name="uq_league_sport_slug"),)


# ---------------------------------------------------------------------------
# Market Type
# ---------------------------------------------------------------------------

class MarketType(Base):
    """e.g. 1X2, Over/Under 2.5, Asian Handicap, BTTS"""

    __tablename__ = "market_type"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    outcome_count: Mapped[int] = mapped_column(Integer, nullable=False, default=2)


# ---------------------------------------------------------------------------
# Match (canonical cross-bookmaker event)
# ---------------------------------------------------------------------------

class Match(Base):
    __tablename__ = "match"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    bookmaker_id: Mapped[int] = mapped_column(
        ForeignKey("bookmaker.id"), nullable=False
    )
    league_id: Mapped[int | None] = mapped_column(
        ForeignKey("league.id"), nullable=True
    )
    external_match_id: Mapped[str] = mapped_column(String(256), nullable=False)
    home_team: Mapped[str] = mapped_column(String(256), nullable=False)
    away_team: Mapped[str] = mapped_column(String(256), nullable=False)
    match_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    sport_slug: Mapped[str] = mapped_column(String(64), nullable=False, default="football")
    is_live: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    bookmaker: Mapped[Bookmaker] = relationship(back_populates="matches")
    league: Mapped[League | None] = relationship(back_populates="matches")
    snapshots: Mapped[list["OddsSnapshot"]] = relationship(back_populates="match")

    __table_args__ = (
        UniqueConstraint(
            "bookmaker_id", "external_match_id", name="uq_match_bookie_external"
        ),
    )


# ---------------------------------------------------------------------------
# OddsSnapshot  — time-series partitioned table
# NOTE: The actual CREATE TABLE ... PARTITION BY RANGE (timestamp) is handled
# in the Alembic migration via op.execute(). SQLAlchemy defines the logical
# model here; partitioning is a PostgreSQL-level concern.
# ---------------------------------------------------------------------------

class OddsSnapshot(Base):
    __tablename__ = "odds_snapshot"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    match_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("match.id"), nullable=False
    )
    bookmaker_id: Mapped[int] = mapped_column(
        ForeignKey("bookmaker.id"), nullable=False
    )
    market_id: Mapped[int] = mapped_column(
        ForeignKey("market_type.id"), nullable=False
    )

    # Outcome label e.g. "home" | "draw" | "away" | "over" | "under"
    outcome: Mapped[str] = mapped_column(String(64), nullable=False)

    # NUMERIC(8,3) avoids IEEE-754 floating-point precision loss
    decimal_odd: Mapped[Decimal] = mapped_column(Numeric(8, 3), nullable=False)

    # Redundant implied probability stored for query performance
    implied_probability: Mapped[Decimal] = mapped_column(
        Numeric(10, 6), nullable=False
    )

    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_suspended: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_void: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Partition key — must be included in PK for PostgreSQL partitioned tables
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    match: Mapped[Match] = relationship(back_populates="snapshots")
    bookmaker: Mapped[Bookmaker] = relationship(back_populates="snapshots")

    __table_args__ = (
        # Partial index — only active, non-suspended odds (hot path)
        Index(
            "idx_odds_bookmaker_market",
            "bookmaker_id",
            "market_id",
            postgresql_where="is_active = true",
        ),
        # Composite index for match-level time-series queries
        Index("idx_odds_match_time", "match_id", "timestamp"),
    )
