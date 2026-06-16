# scrapers/base_scraper.py
from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any

import redis.asyncio as aioredis
from loguru import logger

from core.config import get_settings
from core.math_engine import safe_decimal
from core.metrics import (
    cloudflare_bypass_failure_total,
    cloudflare_bypass_success_total,
    scraper_errors_total,
    scraper_latency_seconds,
    odds_staleness_seconds,
)

settings = get_settings()


class OddsPayload:
    """Normalised odds payload emitted by every scraper."""

    __slots__ = (
        "bookmaker_slug",
        "external_match_id",
        "home_team",
        "away_team",
        "match_time_iso",
        "sport_slug",
        "is_live",
        "market_slug",
        "outcome",
        "decimal_odd",
        "is_suspended",
        "scraped_at",
    )

    def __init__(
        self,
        *,
        bookmaker_slug: str,
        external_match_id: str,
        home_team: str,
        away_team: str,
        match_time_iso: str,
        sport_slug: str,
        is_live: bool,
        market_slug: str,
        outcome: str,
        decimal_odd: Decimal,
        is_suspended: bool = False,
        scraped_at: float | None = None,
    ) -> None:
        self.bookmaker_slug = bookmaker_slug
        self.external_match_id = external_match_id
        self.home_team = home_team
        self.away_team = away_team
        self.match_time_iso = match_time_iso
        self.sport_slug = sport_slug
        self.is_live = is_live
        self.market_slug = market_slug
        self.outcome = outcome
        self.decimal_odd = decimal_odd
        self.is_suspended = is_suspended
        self.scraped_at = scraped_at or time.time()

    def to_dict(self) -> dict[str, Any]:
        return {
            "bookmaker_slug": self.bookmaker_slug,
            "external_match_id": self.external_match_id,
            "home_team": self.home_team,
            "away_team": self.away_team,
            "match_time_iso": self.match_time_iso,
            "sport_slug": self.sport_slug,
            "is_live": self.is_live,
            "market_slug": self.market_slug,
            "outcome": self.outcome,
            "decimal_odd": str(self.decimal_odd),
            "is_suspended": self.is_suspended,
            "scraped_at": self.scraped_at,
        }


class BaseScraper(ABC):
    """
    Abstract base for all bookmaker scrapers.

    Dual-engine architecture:
      Engine A: Playwright — JS-heavy sites, Cloudflare bypass
      Engine B: curl_cffi              — Direct REST APIs, TLS fingerprint bypass

    Subclasses implement `_fetch_with_playwright` and/or `_fetch_with_curl_cffi`,
    then override `scrape` to orchestrate which engine to use with fallback.
    """

    bookmaker_slug: str = ""
    engine_primary: str = "curl_cffi"  # "playwright" | "curl_cffi" | "websocket"

    def __init__(self, redis_client: aioredis.Redis) -> None:
        self._redis = redis_client
        self._cookie_cache_key = f"cookies:{self.bookmaker_slug}"
        self._session_cache_key = f"session:{self.bookmaker_slug}"

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    async def scrape(self) -> list[OddsPayload]:
        """
        Entry point called by Celery tasks.
        Attempts primary engine, falls back to secondary on failure.
        """
        start = time.perf_counter()
        payloads: list[OddsPayload] = []

        try:
            payloads = await self._scrape_primary()
            cloudflare_bypass_success_total.labels(
                bookmaker=self.bookmaker_slug, method=self.engine_primary
            ).inc()
        except Exception as primary_exc:
            logger.warning(
                "Primary engine failed, attempting fallback",
                bookmaker=self.bookmaker_slug,
                engine=self.engine_primary,
                error=str(primary_exc),
            )
            scraper_errors_total.labels(
                bookmaker=self.bookmaker_slug, error_type="primary_engine_failure"
            ).inc()
            try:
                payloads = await self._scrape_fallback()
            except Exception as fallback_exc:
                logger.error(
                    "Both engines failed",
                    bookmaker=self.bookmaker_slug,
                    fallback_error=str(fallback_exc),
                )
                scraper_errors_total.labels(
                    bookmaker=self.bookmaker_slug, error_type="all_engines_failed"
                ).inc()
                cloudflare_bypass_failure_total.labels(
                    bookmaker=self.bookmaker_slug
                ).inc()
                raise

        elapsed = time.perf_counter() - start
        scraper_latency_seconds.labels(
            bookmaker=self.bookmaker_slug, engine=self.engine_primary
        ).observe(elapsed)
        odds_staleness_seconds.labels(bookmaker=self.bookmaker_slug).set(0)

        logger.info(
            "Scrape complete",
            bookmaker=self.bookmaker_slug,
            payloads=len(payloads),
            elapsed_s=round(elapsed, 3),
        )
        return payloads

    # ------------------------------------------------------------------
    # Engine dispatch (subclasses set these via scrape())
    # ------------------------------------------------------------------

    async def _scrape_primary(self) -> list[OddsPayload]:
        if self.engine_primary == "playwright":
            return await self._fetch_with_playwright()
        elif self.engine_primary == "websocket":
            return await self._fetch_with_websocket()
        else:
            return await self._fetch_with_curl_cffi()

    async def _scrape_fallback(self) -> list[OddsPayload]:
        """Default fallback: always try curl_cffi."""
        return await self._fetch_with_curl_cffi()

    # ------------------------------------------------------------------
    # Abstract engine implementations
    # ------------------------------------------------------------------

    @abstractmethod
    async def _fetch_with_playwright(self) -> list[OddsPayload]:
        """Engine A: Playwright network interception."""
        ...

    @abstractmethod
    async def _fetch_with_curl_cffi(self) -> list[OddsPayload]:
        """Engine B: curl_cffi TLS-spoofed direct requests."""
        ...

    async def _fetch_with_websocket(self) -> list[OddsPayload]:
        """Engine C: WebSocket streaming (override in WS-capable scrapers)."""
        raise NotImplementedError(
            f"{self.__class__.__name__} does not implement WebSocket engine"
        )

    # ------------------------------------------------------------------
    # Cookie / session cache helpers
    # ------------------------------------------------------------------

    async def _cache_cookies(self, cookies: dict[str, str]) -> None:
        import json
        await self._redis.setex(
            self._cookie_cache_key,
            settings.cookie_cache_ttl_seconds,
            json.dumps(cookies),
        )
        logger.debug("Cookies cached", bookmaker=self.bookmaker_slug)

    async def _get_cached_cookies(self) -> dict[str, str] | None:
        import json
        raw = await self._redis.get(self._cookie_cache_key)
        if raw:
            return json.loads(raw)
        return None

    async def _invalidate_cookie_cache(self) -> None:
        await self._redis.delete(self._cookie_cache_key)
        logger.debug("Cookie cache invalidated", bookmaker=self.bookmaker_slug)

    # ------------------------------------------------------------------
    # 2Captcha integration
    # ------------------------------------------------------------------

    async def _solve_captcha(
        self, site_key: str, page_url: str, captcha_type: str = "turnstile"
    ) -> str | None:
        """
        Send captcha to 2captcha and return the solved token.
        captcha_type: "turnstile" | "hcaptcha" | "recaptcha"
        """
        if not settings.twocaptcha_api_key:
            logger.warning("No 2captcha API key configured; skipping solve")
            return None

        import httpx

        api_key = settings.twocaptcha_api_key

        # Submit captcha task
        submit_url = "https://2captcha.com/in.php"
        params: dict[str, str] = {
            "key": api_key,
            "json": "1",
            "pageurl": page_url,
            "sitekey": site_key,
        }
        if captcha_type == "turnstile":
            params["method"] = "turnstile"
        elif captcha_type == "hcaptcha":
            params["method"] = "hcaptcha"
        else:
            params["method"] = "userrecaptcha"

        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(submit_url, data=params)
                data = resp.json()
                if data.get("status") != 1:
                    logger.error("2captcha submit failed", response=data)
                    return None
                task_id = data["request"]

            # Poll for result (2captcha avg solve: 15-60s)
            result_url = "https://2captcha.com/res.php"
            for attempt in range(30):
                await asyncio.sleep(5)
                async with httpx.AsyncClient(timeout=10) as client:
                    result = await client.get(
                        result_url,
                        params={"key": api_key, "action": "get", "id": task_id, "json": "1"},
                    )
                    result_data = result.json()
                    if result_data.get("status") == 1:
                        token = result_data["request"]
                        logger.info(
                            "Captcha solved",
                            bookmaker=self.bookmaker_slug,
                            captcha_type=captcha_type,
                            attempts=attempt + 1,
                        )
                        return token
                    if result_data.get("request") != "CAPCHA_NOT_READY":
                        logger.error("2captcha error", response=result_data)
                        return None

            logger.error("2captcha timed out after 30 polls")
            return None

        except Exception as exc:
            logger.error("2captcha request failed", error=str(exc))
            return None

    # ------------------------------------------------------------------
    # Proxy helpers
    # ------------------------------------------------------------------

    @property
    def _proxy_config(self) -> dict[str, str] | None:
        if settings.http_proxy:
            return {"http": settings.http_proxy, "https": settings.https_proxy or settings.http_proxy}
        return None

    @property
    def _playwright_proxy(self) -> dict[str, str] | None:
        if settings.http_proxy:
            return {"server": settings.http_proxy}
        return None

    # ------------------------------------------------------------------
    # Publish to Redis Pub/Sub
    # ------------------------------------------------------------------

    async def publish_to_redis(self, payloads: list[OddsPayload]) -> None:
        import json
        channel = settings.redis_pubsub_channel
        pipe = self._redis.pipeline()
        for payload in payloads:
            pipe.publish(channel, json.dumps(payload.to_dict()))
        await pipe.execute()
        logger.debug(
            "Published odds to Redis",
            channel=channel,
            count=len(payloads),
        )
