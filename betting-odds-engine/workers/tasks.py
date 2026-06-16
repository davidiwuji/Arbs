# workers/tasks.py
from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Any

from celery import Task
from celery.utils.log import get_task_logger
from loguru import logger as loguru_logger

from workers.celery_app import celery_app
from core.config import get_settings
from core.math_engine import detect_arbitrage, safe_decimal
from core.metrics import (
    active_surebets_count,
    odds_snapshots_ingested_total,
    odds_staleness_seconds,
    scraper_errors_total,
)

settings = get_settings()
task_logger = get_task_logger(__name__)

# ---------------------------------------------------------------------------
# Bookmaker → scraper class + instantiation args
# Format: slug → (class_path, extra_kwargs)
# GenericScraper accepts bookmaker_slug kwarg for configuration lookup
# ---------------------------------------------------------------------------

SCRAPER_REGISTRY: dict[str, tuple[str, dict]] = {
    # Dedicated Playwright scrapers
    "bet9ja":        ("scrapers.bet9ja_scraper.Bet9jaScraper",     {}),
    "sportybet":     ("scrapers.sportybet_scraper.SportybetScraper", {}),

    # Generic configurable scrapers (URLs in scrapers/generic_scraper.py)
    "betking":       ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "betking"}),
    "accessbet":     ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "accessbet"}),
    "1xbet":         ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "1xbet"}),
    "merrybet":      ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "merrybet"}),
    "betpawa":       ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "betpawa"}),
    "bangbet":       ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "bangbet"}),
    "betway":        ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "betway"}),
    "nairabet":      ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "nairabet"}),
    "22bet":         ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "22bet"}),
    "melbet":        ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "melbet"}),
    "surebet247":    ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "surebet247"}),
    "betbonanza":    ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "betbonanza"}),
    "paripesa":      ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "paripesa"}),
    "mozzartbet":    ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "mozzartbet"}),
    "livescorebet":  ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "livescorebet"}),
    "hollywoodbets": ("scrapers.generic_scraper.GenericScraper",    {"bookmaker_slug": "hollywoodbets"}),
}

ALL_BOOKMAKERS = list(SCRAPER_REGISTRY.keys())


def _run_async(coro: Any) -> Any:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _build_scraper(slug: str, redis_client: Any) -> Any:
    """Instantiate a scraper by slug, passing any required extra kwargs."""
    class_path, extra_kwargs = SCRAPER_REGISTRY[slug]
    module_path, class_name = class_path.rsplit(".", 1)
    import importlib
    module = importlib.import_module(module_path)
    ScraperClass = getattr(module, class_name)
    return ScraperClass(redis_client, **extra_kwargs)


class BaseScraperTask(Task):
    abstract = True

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        bookmaker = args[0] if args else "unknown"
        loguru_logger.error("Celery task failed", task=self.name, bookmaker=bookmaker, error=str(exc))
        scraper_errors_total.labels(bookmaker=str(bookmaker), error_type=type(exc).__name__).inc()

    def on_retry(self, exc, task_id, args, kwargs, einfo):
        bookmaker = args[0] if args else "unknown"
        loguru_logger.warning("Celery task retrying", task=self.name, bookmaker=bookmaker, error=str(exc))


@celery_app.task(
    bind=True, base=BaseScraperTask,
    name="workers.tasks.scrape_live_odds",
    autoretry_for=(Exception,), retry_backoff=True,
    retry_backoff_max=60, retry_jitter=True, max_retries=3,
    soft_time_limit=45, time_limit=60,
)
def scrape_live_odds(self: Task, bookmaker_slug: str | None) -> dict[str, Any]:
    targets = [bookmaker_slug] if bookmaker_slug else ALL_BOOKMAKERS
    results: dict[str, Any] = {}
    for slug in targets:
        try:
            results[slug] = _run_async(_async_scrape_and_persist(slug, is_live=True))
        except Exception as exc:
            results[slug] = {"status": "error", "error": str(exc)}
    return results


@celery_app.task(
    bind=True, base=BaseScraperTask,
    name="workers.tasks.scrape_prematch_odds",
    autoretry_for=(Exception,), retry_backoff=True,
    retry_backoff_max=600, retry_jitter=True,
    max_retries=settings.scraper_retry_max,
    soft_time_limit=90, time_limit=120,
)
def scrape_prematch_odds(self: Task, bookmaker_slug: str | None) -> dict[str, Any]:
    targets = [bookmaker_slug] if bookmaker_slug else ALL_BOOKMAKERS
    results: dict[str, Any] = {}
    for slug in targets:
        try:
            results[slug] = _run_async(_async_scrape_and_persist(slug, is_live=False))
        except Exception as exc:
            loguru_logger.error("Pre-match scrape failed", bookmaker=slug, error=str(exc))
            results[slug] = {"status": "error", "error": str(exc)}
    return results


@celery_app.task(
    bind=True, name="workers.tasks.run_arbitrage_scan",
    soft_time_limit=30, time_limit=45, max_retries=2,
    autoretry_for=(Exception,), retry_backoff=True,
)
def run_arbitrage_scan(self: Task) -> dict[str, Any]:
    return _run_async(_async_arbitrage_scan())


@celery_app.task(
    bind=True, name="workers.tasks.update_bookmaker_health",
    soft_time_limit=60, time_limit=90,
)
def update_bookmaker_health(self: Task) -> dict[str, str]:
    return _run_async(_async_health_check())


async def _async_scrape_and_persist(bookmaker_slug: str, *, is_live: bool) -> dict[str, Any]:
    import redis.asyncio as aioredis
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from sqlalchemy import select
    from db.models import Bookmaker, Match, OddsSnapshot, MarketType
    from core.math_engine import calculate_implied_prob
    import uuid

    redis_client = aioredis.from_url(settings.redis_url, decode_responses=True)
    try:
        if bookmaker_slug not in SCRAPER_REGISTRY:
            raise ValueError(f"No scraper registered for: {bookmaker_slug}")

        scraper = _build_scraper(bookmaker_slug, redis_client)
        payloads = await scraper.scrape()

        if not payloads:
            loguru_logger.warning("Scraper returned 0 payloads — endpoint may need verifying",
                                  bookmaker=bookmaker_slug)
            return {"status": "empty", "bookmaker": bookmaker_slug, "count": 0,
                    "hint": "Run: docker compose exec celery_worker python -m scrapers.probe " + bookmaker_slug}

        await scraper.publish_to_redis(payloads)

        engine = create_async_engine(settings.database_url, pool_size=5, max_overflow=10)
        SessionFactory = async_sessionmaker(engine, expire_on_commit=False)
        rows_inserted = 0

        async with SessionFactory() as session:
            bookie_result = await session.execute(
                select(Bookmaker).where(Bookmaker.slug == bookmaker_slug)
            )
            bookie = bookie_result.scalar_one_or_none()
            if not bookie:
                loguru_logger.error("Bookmaker not in DB — run: alembic upgrade head",
                                    slug=bookmaker_slug)
                return {"status": "error", "error": "bookmaker not in DB — run migrations"}

            market_result = await session.execute(select(MarketType))
            market_map = {m.slug: m.id for m in market_result.scalars().all()}

            for payload in payloads:
                try:
                    match_result = await session.execute(
                        select(Match).where(
                            Match.bookmaker_id == bookie.id,
                            Match.external_match_id == payload.external_match_id,
                        )
                    )
                    match = match_result.scalar_one_or_none()

                    if not match:
                        from datetime import datetime, timezone
                        try:
                            match_dt = datetime.fromisoformat(
                                payload.match_time_iso.replace("Z", "+00:00")
                            )
                        except ValueError:
                            match_dt = datetime.now(tz=timezone.utc)

                        match = Match(
                            id=uuid.uuid4(),
                            bookmaker_id=bookie.id,
                            external_match_id=payload.external_match_id,
                            home_team=payload.home_team,
                            away_team=payload.away_team,
                            match_time=match_dt,
                            sport_slug=payload.sport_slug,
                            is_live=payload.is_live,
                        )
                        session.add(match)
                        await session.flush()

                    market_id = market_map.get(payload.market_slug)
                    if not market_id:
                        continue

                    implied_prob = calculate_implied_prob(payload.decimal_odd)
                    session.add(OddsSnapshot(
                        match_id=match.id,
                        bookmaker_id=bookie.id,
                        market_id=market_id,
                        outcome=payload.outcome,
                        decimal_odd=payload.decimal_odd,
                        implied_probability=implied_prob,
                        is_active=True,
                        is_suspended=payload.is_suspended,
                        is_void=False,
                    ))

                    # Write to Redis hash for arb scanner
                    await redis_client.hset(
                        f"odds:match:{payload.external_match_id}",
                        f"{bookmaker_slug}:{payload.outcome}",
                        str(payload.decimal_odd),
                    )
                    await redis_client.expire(f"odds:match:{payload.external_match_id}", 1800)
                    rows_inserted += 1

                except Exception as e:
                    loguru_logger.warning("Row persist failed", bookmaker=bookmaker_slug, error=str(e))

            from datetime import datetime, timezone
            bookie.last_scraped_at = datetime.now(tz=timezone.utc)
            bookie.health_status = "healthy" if rows_inserted > 0 else "degraded"
            await session.commit()

        await engine.dispose()
        odds_snapshots_ingested_total.labels(
            bookmaker=bookmaker_slug,
            market_type="live" if is_live else "prematch",
        ).inc(rows_inserted)
        odds_staleness_seconds.labels(bookmaker=bookmaker_slug).set(0)

        return {
            "status": "ok",
            "bookmaker": bookmaker_slug,
            "payloads": len(payloads),
            "rows_inserted": rows_inserted,
        }
    finally:
        await redis_client.aclose()


async def _async_arbitrage_scan() -> dict[str, Any]:
    import redis.asyncio as aioredis
    redis_client = aioredis.from_url(settings.redis_url, decode_responses=True)
    try:
        arb_results: list[dict[str, Any]] = []
        match_keys = await redis_client.keys("odds:match:*")

        for match_key in match_keys[:500]:
            try:
                raw = await redis_client.hgetall(match_key)
                if not raw:
                    continue

                bookmaker_odds: dict[str, dict[str, Decimal]] = {}
                for field, value in raw.items():
                    try:
                        bookie, outcome = field.rsplit(":", 1)
                        decimal_odd = safe_decimal(value)
                        if bookie not in bookmaker_odds:
                            bookmaker_odds[bookie] = {}
                        bookmaker_odds[bookie][outcome] = decimal_odd
                    except Exception:
                        continue

                if len(bookmaker_odds) < 2:
                    continue

                arb = detect_arbitrage(bookmaker_odds, bankroll=Decimal("100000"))
                if arb.is_arbitrage:
                    match_id = match_key.split(":", 2)[-1]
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
            except Exception as exc:
                loguru_logger.warning("Arb scan error", key=match_key, error=str(exc))

        await redis_client.setex("arb:results", 60, json.dumps(arb_results))
        active_surebets_count.labels(sport="football").set(len(arb_results))
        loguru_logger.info("Arbitrage scan complete", surebets=len(arb_results))
        return {"status": "ok", "surebets_found": len(arb_results)}
    finally:
        await redis_client.aclose()


async def _async_health_check() -> dict[str, str]:
    from datetime import datetime, timezone
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from sqlalchemy import select
    from db.models import Bookmaker

    engine = create_async_engine(settings.database_url, pool_size=2)
    SessionFactory = async_sessionmaker(engine, expire_on_commit=False)
    statuses: dict[str, str] = {}

    async with SessionFactory() as session:
        result = await session.execute(
            select(Bookmaker).where(Bookmaker.is_active == True)
        )
        bookmakers = result.scalars().all()
        now = datetime.now(tz=timezone.utc)

        for bookie in bookmakers:
            if bookie.last_scraped_at is None:
                status = "unknown"
            else:
                age = (now - bookie.last_scraped_at).total_seconds()
                status = "healthy" if age < 60 else "degraded" if age < 300 else "down"
                odds_staleness_seconds.labels(bookmaker=bookie.slug).set(age)

            bookie.health_status = status
            statuses[bookie.slug] = status

        await session.commit()

    await engine.dispose()
    loguru_logger.info("Health check complete", statuses=statuses)
    return statuses
