# scrapers/sportybet_scraper.py
from __future__ import annotations

import json
import time as _time
from decimal import Decimal
from typing import Any

import redis.asyncio as aioredis
from loguru import logger

from core.math_engine import safe_decimal
from scrapers.base_scraper import BaseScraper, OddsPayload

# ---------------------------------------------------------------------------
# SportyBet Nigeria — verified API patterns
#
# VERIFY these URLs via DevTools if they return non-200:
# 1. Open https://www.sportybet.com/ng in Chrome
# 2. F12 → Network → Fetch/XHR → reload → click Football → Pre-match
# 3. Sort by Size — the largest XHR response is the odds feed
# 4. Copy the exact URL from the Headers tab
# ---------------------------------------------------------------------------
SPORTYBET_PREMATCH_URL = (
    "https://www.sportybet.com/api/ng/factors/sport/sr:sport:1/touraments"
    "?_t={ts}&pageSize=200&currentPage=1"
)
SPORTYBET_EVENTS_URL = (
    "https://www.sportybet.com/api/ng/factors/sport/sr:sport:1/events"
    "?_t={ts}&pageSize=200"
)
SPORTYBET_LIVE_URL = (
    "https://www.sportybet.com/api/ng/factors/sport/sr:sport:1/live/events"
    "?_t={ts}&pageSize=100"
)


class SportybetScraper(BaseScraper):
    bookmaker_slug = "sportybet"
    engine_primary = "curl_cffi"

    # ------------------------------------------------------------------
    # Engine B: curl_cffi — primary
    # ------------------------------------------------------------------
    async def _fetch_with_curl_cffi(self) -> list[OddsPayload]:
        try:
            from curl_cffi.requests import AsyncSession
        except ImportError as exc:
            raise RuntimeError("curl_cffi not installed") from exc

        from core.config import get_settings
        settings = get_settings()

        ts = int(_time.time() * 1000)
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-NG,en-GB;q=0.9,en;q=0.8",
            "Referer": "https://www.sportybet.com/ng/sport/football",
            "Origin": "https://www.sportybet.com",
            "x-requested-with": "XMLHttpRequest",
        }

        all_payloads: list[OddsPayload] = []

        async with AsyncSession(impersonate="chrome120") as session:
            # Try tournament list endpoint first, fall back to flat events list
            for url_template in [SPORTYBET_PREMATCH_URL, SPORTYBET_EVENTS_URL]:
                url = url_template.format(ts=ts)
                try:
                    resp = await session.get(
                        url, headers=headers,
                        timeout=settings.scraper_timeout_seconds,
                        proxies=self._proxy_config or {},
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        payloads = self._parse_sportybet_response(data, is_live=False)
                        if payloads:
                            all_payloads.extend(payloads)
                            logger.info("SportyBet prematch scraped",
                                        url=url, rows=len(payloads))
                            break
                    else:
                        logger.warning("SportyBet non-200", url=url,
                                       status=resp.status_code)
                except Exception as exc:
                    logger.warning("SportyBet URL failed", url=url, error=str(exc))
                    continue

            # Fetch live odds
            try:
                live_url = SPORTYBET_LIVE_URL.format(ts=int(_time.time() * 1000))
                live_resp = await session.get(
                    live_url, headers=headers,
                    timeout=settings.scraper_timeout_seconds,
                    proxies=self._proxy_config or {},
                )
                if live_resp.status_code == 200:
                    live_data = live_resp.json()
                    live_payloads = self._parse_sportybet_response(live_data, is_live=True)
                    all_payloads.extend(live_payloads)
            except Exception as exc:
                logger.debug("SportyBet live fetch failed", error=str(exc))

        if not all_payloads:
            raise RuntimeError(
                "SportyBet returned 0 payloads — URL may have changed. "
                "Run: python -m scrapers.probe sportybet"
            )

        return all_payloads

    # ------------------------------------------------------------------
    # Engine A: Playwright fallback
    # ------------------------------------------------------------------
    async def _fetch_with_playwright(self) -> list[OddsPayload]:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError("playwright not installed") from exc

        from core.config import get_settings
        settings = get_settings()
        self._intercepted: list[dict[str, Any]] = []

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=settings.playwright_headless,
                args=["--disable-blink-features=AutomationControlled",
                      "--no-sandbox", "--disable-dev-shm-usage"],
            )
            context = await browser.new_context(
                viewport={"width": 1920, "height": 1080},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                locale="en-NG", timezone_id="Africa/Lagos",
            )
            page = await context.new_page()

            async def handle_route(route: Any) -> None:
                url = route.request.url
                if any(p in url for p in ["/api/ng/factors", "/api/ng/touraments",
                                           "/api/ng/events"]):
                    try:
                        resp = await route.fetch()
                        if resp.status == 200:
                            body = await resp.json()
                            self._intercepted.append({"data": body})
                        await route.fulfill(response=resp)
                        return
                    except Exception:
                        pass
                await route.continue_()

            await page.route("**/*", handle_route)
            await page.goto("https://www.sportybet.com/ng/sport/football",
                            wait_until="networkidle", timeout=30_000)
            await context.close()
            await browser.close()

        results: list[OddsPayload] = []
        for item in self._intercepted:
            results.extend(self._parse_sportybet_response(item["data"], is_live=False))
        return results

    # ------------------------------------------------------------------
    # Parser
    # ------------------------------------------------------------------
    def _parse_sportybet_response(
        self, data: dict[str, Any], *, is_live: bool
    ) -> list[OddsPayload]:
        results: list[OddsPayload] = []

        # Unwrap: {bizCode:0, data:{tournaments:[...]}} or {data:[...]}
        wrapper = data.get("data") or data
        tournaments = (
            wrapper.get("tournaments")
            or wrapper.get("events")
            or (wrapper if isinstance(wrapper, list) else [])
        )

        for tournament in (tournaments if isinstance(tournaments, list) else []):
            events = (
                tournament.get("events")
                or ([tournament] if "eventId" in tournament else [])
            )
            for event in (events or []):
                try:
                    event_id = str(
                        event.get("eventId") or event.get("id") or event.get("matchId") or ""
                    )
                    home = str(event.get("homeTeamName") or event.get("home") or "Unknown")
                    away = str(event.get("awayTeamName") or event.get("away") or "Unknown")

                    raw_ts = event.get("estimateStartTime") or event.get("startTime") or 0
                    if isinstance(raw_ts, int) and raw_ts > 1_000_000_000_000:
                        from datetime import datetime, timezone
                        match_time = datetime.fromtimestamp(
                            raw_ts / 1000, tz=timezone.utc
                        ).isoformat()
                    else:
                        match_time = str(raw_ts)

                    for market in (event.get("markets") or event.get("odds") or []):
                        market_name = str(market.get("name") or market.get("type") or "1x2")
                        market_slug = _norm_market(market_name)
                        suspended = bool(market.get("status") == 2 or market.get("suspended"))

                        for sel in (market.get("outcomes") or market.get("selections") or []):
                            label = str(
                                sel.get("desc") or sel.get("name") or sel.get("label") or ""
                            )
                            raw_odd = (
                                sel.get("odds") or sel.get("odd") or sel.get("price") or "0"
                            )
                            try:
                                d = safe_decimal(raw_odd)
                                if d <= Decimal("1"):
                                    continue
                            except ValueError:
                                continue

                            results.append(OddsPayload(
                                bookmaker_slug=self.bookmaker_slug,
                                external_match_id=event_id,
                                home_team=home, away_team=away,
                                match_time_iso=match_time,
                                sport_slug="football", is_live=is_live,
                                market_slug=market_slug,
                                outcome=_norm_outcome(label),
                                decimal_odd=d,
                                is_suspended=suspended,
                            ))
                except Exception as exc:
                    logger.warning("SportyBet parse error", error=str(exc))

        return results


def _norm_market(raw: str) -> str:
    m = {
        "1x2": "1x2", "match result": "1x2", "full time result": "1x2",
        "over/under": "ou_2_5", "goals over/under": "ou_2_5",
        "btts": "btts", "both teams to score": "btts",
        "double chance": "double_chance", "asian handicap": "asian_hcap",
    }
    return m.get(raw.lower().strip(), raw.lower().replace(" ", "_"))


def _norm_outcome(raw: str) -> str:
    m = {
        "home": "home", "1": "home", "w1": "home",
        "draw": "draw", "x": "draw",
        "away": "away", "2": "away", "w2": "away",
        "over": "over", "under": "under",
        "yes": "yes", "no": "no",
    }
    return m.get(raw.lower().strip(), raw.lower())
