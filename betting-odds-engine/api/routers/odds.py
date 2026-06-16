# api/routers/odds.py
from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from decimal import Decimal
from typing import Any
from uuid import UUID

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Query, status
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field
from sse_starlette.sse import EventSourceResponse
from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db, get_redis, rate_limit
from core.config import get_settings
from core.math_engine import (
    ArbitrageResult,
    calculate_implied_prob,
    calculate_margin,
    decimal_to_american,
    detect_arbitrage,
    safe_decimal,
)
from core.metrics import api_requests_total, sse_connections_active
from db.models import Bookmaker, Match, MarketType, OddsSnapshot

settings = get_settings()
router = APIRouter(prefix="/api/v1/odds", tags=["odds"])


# ---------------------------------------------------------------------------
# Pydantic V2 response models
# ---------------------------------------------------------------------------

class OddsEntrySchema(BaseModel):
    model_config = ConfigDict(strict=True)

    bookmaker_slug: str
    bookmaker_name: str
    match_id: str
    home_team: str
    away_team: str
    market_slug: str
    outcome: str
    decimal_odd: Decimal = Field(gt=Decimal("1.01"), lt=Decimal("1000.0"))
    american_odd: str
    implied_probability: Decimal = Field(gt=Decimal("0"), lt=Decimal("1"))
    is_suspended: bool
    is_live: bool
    timestamp: str


class BestOddSchema(BaseModel):
    model_config = ConfigDict(strict=True)

    bookmaker: str
    decimal_odd: Decimal = Field(gt=Decimal("1.01"))
    american_odd: str


class StakeSchema(BaseModel):
    model_config = ConfigDict(strict=True)

    bookmaker: str
    outcome: str
    stake_ngn: Decimal = Field(gt=Decimal("0"))
    decimal_odd: Decimal = Field(gt=Decimal("1.01"))
    potential_return_ngn: Decimal


class ArbitrageOpportunitySchema(BaseModel):
    model_config = ConfigDict(strict=True)

    match_id: str
    home_team: str
    away_team: str
    sport_slug: str
    is_live: bool
    roi_percent: Decimal
    margin_percent: Decimal
    total_implied_prob: Decimal
    bankroll_ngn: Decimal
    best_odds: dict[str, BestOddSchema]
    stake_distribution: list[StakeSchema]


class ArbitrageListResponse(BaseModel):
    model_config = ConfigDict(strict=True)

    count: int
    opportunities: list[ArbitrageOpportunitySchema]


class BookmakerHealthSchema(BaseModel):
    model_config = ConfigDict(strict=True)

    slug: str
    display_name: str
    health_status: str
    last_scraped_at: str | None
    scraper_engine: str


class HealthResponse(BaseModel):
    model_config = ConfigDict(strict=True)

    status: str
    bookmakers: list[BookmakerHealthSchema]


# ---------------------------------------------------------------------------
# GET /api/v1/odds/arbitrage
# ---------------------------------------------------------------------------

@router.get(
    "/arbitrage",
    response_model=ArbitrageListResponse,
    status_code=status.HTTP_200_OK,
    summary="List active arbitrage opportunities",
    description=(
        "Returns all currently detected surebet (arbitrage) opportunities "
        "across Nigerian bookmakers. Results are cached and refreshed every 20s. "
        "Includes exact stake distribution for a 100,000 NGN bankroll."
    ),
    dependencies=[Depends(rate_limit)],
)
async def get_arbitrage_opportunities(
    sport: str = Query(default="football", description="Sport slug to filter by"),
    min_roi: float = Query(default=0.1, ge=0.01, description="Minimum ROI % to include"),
    redis: aioredis.Redis = Depends(get_redis),
    db: AsyncSession = Depends(get_db),
) -> ArbitrageListResponse:
    api_requests_total.labels(method="GET", endpoint="/arbitrage", status_code=200).inc()

    # Try cache first
    cached = await redis.get("arb:results")
    if cached:
        try:
            raw_results: list[dict[str, Any]] = json.loads(cached)
        except json.JSONDecodeError:
            raw_results = []
    else:
        # Cache miss — run scan on-demand (slower)
        raw_results = await _run_live_arbitrage_scan(db)

    # Enrich with match details and filter
    opportunities: list[ArbitrageOpportunitySchema] = []
    for arb in raw_results:
        try:
            roi = Decimal(str(arb.get("roi_percent", "0")))
            if float(roi) < min_roi:
                continue

            match_id = arb.get("match_id", "")
            match = await _get_match(db, match_id)
            if match and match.sport_slug != sport:
                continue

            home = match.home_team if match else "Unknown"
            away = match.away_team if match else "Unknown"
            is_live = match.is_live if match else False

            best_odds_out: dict[str, BestOddSchema] = {}
            for outcome, odds_info in (arb.get("best_odds") or {}).items():
                try:
                    odd = Decimal(str(odds_info["odd"]))
                    best_odds_out[outcome] = BestOddSchema(
                        bookmaker=odds_info["bookmaker"],
                        decimal_odd=odd,
                        american_odd=decimal_to_american(odd),
                    )
                except Exception:
                    pass

            stakes: list[StakeSchema] = []
            for bookie, outcome_stakes in (arb.get("stake_distribution") or {}).items():
                for outcome, stake_str in outcome_stakes.items():
                    try:
                        stake = Decimal(str(stake_str))
                        best = best_odds_out.get(outcome)
                        if best:
                            potential = (stake * best.decimal_odd).quantize(Decimal("0.01"))
                            stakes.append(StakeSchema(
                                bookmaker=bookie,
                                outcome=outcome,
                                stake_ngn=stake,
                                decimal_odd=best.decimal_odd,
                                potential_return_ngn=potential,
                            ))
                    except Exception:
                        pass

            opportunities.append(
                ArbitrageOpportunitySchema(
                    match_id=match_id,
                    home_team=home,
                    away_team=away,
                    sport_slug=sport,
                    is_live=is_live,
                    roi_percent=roi,
                    margin_percent=Decimal(str(arb.get("margin_percent", "0"))),
                    total_implied_prob=Decimal(str(arb.get("total_implied_prob", "0"))),
                    bankroll_ngn=Decimal("100000"),
                    best_odds=best_odds_out,
                    stake_distribution=stakes,
                )
            )
        except Exception as exc:
            logger.warning("Failed to build arb opportunity schema", error=str(exc))

    return ArbitrageListResponse(count=len(opportunities), opportunities=opportunities)


# ---------------------------------------------------------------------------
# GET /api/v1/odds/match/{match_id}
# ---------------------------------------------------------------------------

@router.get(
    "/match/{match_id}",
    response_model=list[OddsEntrySchema],
    status_code=status.HTTP_200_OK,
    summary="Get latest odds for a match across all bookmakers",
    dependencies=[Depends(rate_limit)],
)
async def get_match_odds(
    match_id: str,
    market: str = Query(default="1x2", description="Market slug"),
    db: AsyncSession = Depends(get_db),
) -> list[OddsEntrySchema]:
    api_requests_total.labels(method="GET", endpoint="/match/{match_id}", status_code=200).inc()

    # Validate match exists
    match = await _get_match(db, match_id)
    if not match:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Match '{match_id}' not found",
        )

    # Validate market
    market_result = await db.execute(
        select(MarketType).where(MarketType.slug == market)
    )
    market_type = market_result.scalar_one_or_none()
    if not market_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown market slug: '{market}'",
        )

    # Fetch latest snapshots
    snapshots_result = await db.execute(
        select(OddsSnapshot, Bookmaker)
        .join(Bookmaker, OddsSnapshot.bookmaker_id == Bookmaker.id)
        .where(
            and_(
                OddsSnapshot.match_id == match.id,
                OddsSnapshot.market_id == market_type.id,
                OddsSnapshot.is_active == True,
                OddsSnapshot.is_void == False,
            )
        )
        .order_by(OddsSnapshot.timestamp.desc())
        .limit(200)
    )
    rows = snapshots_result.all()

    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No active odds found for match '{match_id}' market '{market}'",
        )

    results: list[OddsEntrySchema] = []
    for snapshot, bookie in rows:
        if snapshot.is_suspended:
            # Still return but flag it; caller may choose to filter
            pass
        try:
            results.append(OddsEntrySchema(
                bookmaker_slug=bookie.slug,
                bookmaker_name=bookie.display_name,
                match_id=str(match.id),
                home_team=match.home_team,
                away_team=match.away_team,
                market_slug=market,
                outcome=snapshot.outcome,
                decimal_odd=snapshot.decimal_odd,
                american_odd=decimal_to_american(snapshot.decimal_odd),
                implied_probability=snapshot.implied_probability,
                is_suspended=snapshot.is_suspended,
                is_live=match.is_live,
                timestamp=snapshot.timestamp.isoformat(),
            ))
        except Exception as exc:
            logger.warning("Skipping malformed snapshot", snapshot_id=snapshot.id, error=str(exc))

    return results


# ---------------------------------------------------------------------------
# GET /api/v1/odds/stream/{match_id}  — Server-Sent Events
# ---------------------------------------------------------------------------

@router.get(
    "/stream/{match_id}",
    summary="Live odds stream via Server-Sent Events",
    description=(
        "SSE endpoint. Connect with: `curl -N http://host/api/v1/odds/stream/{match_id}`. "
        "Events are pushed whenever odds change for this match. "
        "Heartbeat sent every 25s to keep connection alive."
    ),
    dependencies=[Depends(rate_limit)],
)
async def stream_odds(
    match_id: str,
    redis: aioredis.Redis = Depends(get_redis),
) -> EventSourceResponse:
    sse_connections_active.inc()
    api_requests_total.labels(method="GET", endpoint="/stream/{match_id}", status_code=200).inc()

    async def event_generator() -> AsyncGenerator[dict[str, str], None]:
        pubsub = redis.pubsub()
        try:
            await pubsub.subscribe(settings.redis_pubsub_channel)
            logger.info("SSE client connected", match_id=match_id)

            # Yield initial heartbeat
            yield {"event": "connected", "data": json.dumps({"match_id": match_id})}

            async for message in pubsub.listen():
                if message["type"] != "message":
                    continue
                try:
                    payload: dict[str, Any] = json.loads(message["data"])

                    # Filter to only events for this match
                    if payload.get("external_match_id") != match_id:
                        continue

                    # Validate and enrich
                    raw_odd = payload.get("decimal_odd", "0")
                    decimal_odd = safe_decimal(raw_odd)
                    if decimal_odd <= Decimal("1.01"):
                        continue

                    payload["american_odd"] = decimal_to_american(decimal_odd)
                    payload["implied_probability"] = str(
                        calculate_implied_prob(decimal_odd)
                    )

                    yield {
                        "event": "odds_update",
                        "data": json.dumps(payload),
                        "id": f"{match_id}:{payload.get('scraped_at', '')}",
                    }

                except Exception as exc:
                    logger.warning("SSE frame error", match_id=match_id, error=str(exc))

        except Exception as exc:
            logger.error("SSE generator error", match_id=match_id, error=str(exc))
        finally:
            await pubsub.unsubscribe(settings.redis_pubsub_channel)
            await pubsub.aclose()
            sse_connections_active.dec()
            logger.info("SSE client disconnected", match_id=match_id)

    return EventSourceResponse(
        event_generator(),
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # disable Nginx buffering for SSE
        },
        ping=25,  # heartbeat every 25 seconds
    )


# ---------------------------------------------------------------------------
# GET /api/v1/odds/health
# ---------------------------------------------------------------------------

@router.get(
    "/health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Bookmaker scraper health status",
)
async def get_scraper_health(
    db: AsyncSession = Depends(get_db),
) -> HealthResponse:
    result = await db.execute(select(Bookmaker).where(Bookmaker.is_active == True))
    bookmakers = result.scalars().all()

    schemas = [
        BookmakerHealthSchema(
            slug=b.slug,
            display_name=b.display_name,
            health_status=b.health_status,
            last_scraped_at=b.last_scraped_at.isoformat() if b.last_scraped_at else None,
            scraper_engine=b.scraper_engine,
        )
        for b in bookmakers
    ]

    degraded = [b for b in bookmakers if b.health_status in ("degraded", "down")]
    overall = "degraded" if degraded else "healthy"

    return HealthResponse(status=overall, bookmakers=schemas)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

async def _get_match(db: AsyncSession, match_id: str) -> Match | None:
    """Look up a match by UUID or external_match_id string."""
    try:
        uuid_val = UUID(match_id)
        result = await db.execute(select(Match).where(Match.id == uuid_val))
        return result.scalar_one_or_none()
    except ValueError:
        # Not a UUID — try external_match_id
        result = await db.execute(
            select(Match).where(Match.external_match_id == match_id)
        )
        return result.scalar_one_or_none()


async def _run_live_arbitrage_scan(db: AsyncSession) -> list[dict[str, Any]]:
    """On-demand arbitrage scan querying the DB directly (cache miss path)."""
    from sqlalchemy import func as sqlfunc, desc
    from datetime import datetime, timezone, timedelta

    cutoff = datetime.now(tz=timezone.utc) - timedelta(minutes=5)

    # Get latest snapshot per (match, bookmaker, market, outcome)
    result = await db.execute(
        select(
            OddsSnapshot.match_id,
            OddsSnapshot.outcome,
            OddsSnapshot.decimal_odd,
            Bookmaker.slug.label("bookmaker_slug"),
        )
        .join(Bookmaker, OddsSnapshot.bookmaker_id == Bookmaker.id)
        .where(
            and_(
                OddsSnapshot.is_active == True,
                OddsSnapshot.is_suspended == False,
                OddsSnapshot.is_void == False,
                OddsSnapshot.timestamp >= cutoff,
            )
        )
        .order_by(OddsSnapshot.match_id, OddsSnapshot.outcome, OddsSnapshot.timestamp.desc())
        .limit(5000)
    )
    rows = result.all()

    # Group by match
    match_data: dict[str, dict[str, dict[str, Decimal]]] = {}
    seen: set[tuple] = set()
    for row in rows:
        key = (str(row.match_id), row.bookmaker_slug, row.outcome)
        if key in seen:
            continue
        seen.add(key)
        mid = str(row.match_id)
        if mid not in match_data:
            match_data[mid] = {}
        bookie = row.bookmaker_slug
        if bookie not in match_data[mid]:
            match_data[mid][bookie] = {}
        match_data[mid][bookie][row.outcome] = row.decimal_odd

    arb_results: list[dict[str, Any]] = []
    for match_id, bookmaker_odds in match_data.items():
        if len(bookmaker_odds) < 2:
            continue
        try:
            arb = detect_arbitrage(bookmaker_odds)
            if arb.is_arbitrage:
                arb_results.append({
                    "match_id": match_id,
                    "is_arbitrage": True,
                    "roi_percent": str(arb.roi_percent),
                    "margin_percent": str(arb.margin_percent),
                    "total_implied_prob": str(arb.total_implied_prob),
                    "stake_distribution": {
                        b: {o: str(s) for o, s in os.items()}
                        for b, os in arb.stake_distribution.items()
                    },
                    "best_odds": {
                        o: {"bookmaker": b, "odd": str(odd)}
                        for o, (b, odd) in arb.best_odds.items()
                    },
                })
        except Exception:
            pass

    return arb_results


# ---------------------------------------------------------------------------
# GET /api/v1/odds/bookmakers  — list all bookmakers + status
# (needed by the frontend dashboard)
# ---------------------------------------------------------------------------

@router.get(
    "/bookmakers",
    status_code=status.HTTP_200_OK,
    summary="List all tracked bookmakers",
)
async def get_bookmakers(
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    result = await db.execute(select(Bookmaker))
    bookmakers = result.scalars().all()
    return [
        {
            "slug": b.slug,
            "display_name": b.display_name,
            "country_code": b.country_code,
            "base_url": b.base_url,
            "health_status": b.health_status,
            "scraper_engine": b.scraper_engine,
            "last_scraped_at": b.last_scraped_at.isoformat() if b.last_scraped_at else None,
            "is_active": b.is_active,
        }
        for b in bookmakers
    ]


# ---------------------------------------------------------------------------
# GET /api/v1/odds/matches  — paginated match list (for match browser)
# ---------------------------------------------------------------------------

@router.get(
    "/matches",
    status_code=status.HTTP_200_OK,
    summary="List upcoming/live matches with odds availability",
    dependencies=[Depends(rate_limit)],
)
async def get_matches(
    sport: str = Query(default="football"),
    is_live: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    from sqlalchemy import func as sqlfunc
    from datetime import datetime, timezone, timedelta

    offset = (page - 1) * page_size
    cutoff = datetime.now(tz=timezone.utc) - timedelta(hours=3)

    q = (
        select(Match)
        .where(
            Match.sport_slug == sport,
            Match.is_live == is_live,
            Match.match_time >= cutoff,
        )
        .order_by(Match.match_time.asc())
        .offset(offset)
        .limit(page_size)
    )
    result = await db.execute(q)
    matches = result.scalars().all()

    count_q = select(sqlfunc.count()).select_from(Match).where(
        Match.sport_slug == sport,
        Match.is_live == is_live,
        Match.match_time >= cutoff,
    )
    total = (await db.execute(count_q)).scalar_one()

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "matches": [
            {
                "id": str(m.id),
                "external_match_id": m.external_match_id,
                "home_team": m.home_team,
                "away_team": m.away_team,
                "match_time": m.match_time.isoformat(),
                "sport_slug": m.sport_slug,
                "is_live": m.is_live,
            }
            for m in matches
        ],
    }


# ---------------------------------------------------------------------------
# GET /api/v1/odds/debug  — pipeline status at a glance
# Shows exactly what's in Redis and DB so you can pinpoint where data stops
# ---------------------------------------------------------------------------

@router.get("/debug", status_code=status.HTTP_200_OK, summary="Pipeline debug status")
async def debug_pipeline(
    redis: aioredis.Redis = Depends(get_redis),
    db: AsyncSession = Depends(get_db),
) -> dict:
    from sqlalchemy import func as sqlfunc, text
    from datetime import datetime, timezone

    # 1. Redis odds:match:* keys
    match_keys = await redis.keys("odds:match:*")
    sample_key_data = {}
    for key in match_keys[:3]:
        raw = await redis.hgetall(key)
        sample_key_data[key] = raw

    # 2. arb:results cache
    arb_cache_raw = await redis.get("arb:results")
    arb_cache = []
    if arb_cache_raw:
        try:
            arb_cache = json.loads(arb_cache_raw)
        except Exception:
            pass

    # 3. DB counts
    snapshot_count = (await db.execute(
        sqlfunc.count(OddsSnapshot.id)  # type: ignore[call-overload]
        if False else
        text("SELECT COUNT(*) FROM odds_snapshot")
    )).scalar_one()

    match_count = (await db.execute(
        text("SELECT COUNT(*) FROM match")
    )).scalar_one()

    bookmaker_rows = (await db.execute(
        text("SELECT slug, health_status, last_scraped_at FROM bookmaker ORDER BY slug")
    )).fetchall()

    # 4. Sample recent snapshots
    recent = (await db.execute(
        text("""
            SELECT b.slug, m.home_team, m.away_team, o.outcome,
                   o.decimal_odd, o.timestamp
            FROM odds_snapshot o
            JOIN bookmaker b ON b.id = o.bookmaker_id
            JOIN match m ON m.id = o.match_id
            ORDER BY o.timestamp DESC
            LIMIT 10
        """)
    )).fetchall()

    return {
        "redis": {
            "odds_match_keys_total": len(match_keys),
            "sample_keys": sample_key_data,
            "arb_cache_count": len(arb_cache),
            "arb_cache_sample": arb_cache[:2],
        },
        "database": {
            "total_snapshots": snapshot_count,
            "total_matches": match_count,
            "bookmakers": [
                {
                    "slug": r[0],
                    "health": r[1],
                    "last_scraped": str(r[2]) if r[2] else None,
                }
                for r in bookmaker_rows
            ],
            "recent_snapshots": [
                {
                    "bookmaker": r[0],
                    "match": f"{r[1]} vs {r[2]}",
                    "outcome": r[3],
                    "odd": str(r[4]),
                    "at": str(r[5]),
                }
                for r in recent
            ],
        },
        "diagnosis": _diagnose(len(match_keys), len(arb_cache), snapshot_count),
    }


def _diagnose(redis_keys: int, arb_count: int, db_snapshots: int) -> dict:
    issues = []
    next_step = ""

    if db_snapshots == 0:
        issues.append("No odds in database — scrapers haven't persisted data yet")
        next_step = "Trigger: docker compose exec celery_worker celery -A workers.celery_app call workers.tasks.scrape_prematch_odds --args='[null]'"
    elif redis_keys == 0:
        issues.append("DB has data but Redis odds:match:* keys are empty — tasks.py Redis write may be failing")
        next_step = "Restart worker after applying new tasks.py: docker compose restart celery_worker"
    elif arb_count == 0 and redis_keys < 2:
        issues.append("Too few matches in Redis for cross-bookmaker comparison (need same match on 2+ bookmakers)")
        next_step = "Scrape more bookmakers or wait for real odds — test odds from one source can't produce arbs"
    elif arb_count == 0:
        issues.append(f"{redis_keys} match keys in Redis but 0 arbs found — odds may be test/fake data (all same values)")
        next_step = "Force rebuild image and re-scrape: docker compose build --no-cache celery_worker && docker compose up -d celery_worker"
    else:
        next_step = "Pipeline looks healthy — check /api/v1/odds/arbitrage"

    return {"issues": issues, "next_step": next_step}
