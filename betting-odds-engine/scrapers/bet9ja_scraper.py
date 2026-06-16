# scrapers/bet9ja_scraper.py
from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import redis.asyncio as aioredis
from loguru import logger

from core.math_engine import safe_decimal
from scrapers.base_scraper import BaseScraper, OddsPayload

# ---------------------------------------------------------------------------
# VERIFY: Bet9ja API endpoint patterns
#
# How to find the correct URLs:
# 1. Open https://web.bet9ja.com in Chrome
# 2. Open DevTools (F12) → Network tab → Filter by "Fetch/XHR"
# 3. Refresh the page and click on "Football" or any sport
# 4. Sort by Size, look for large JSON responses
# 5. Right-click the request → Copy → Copy as cURL
# 6. The URL pattern will look similar to those below; update accordingly.
#
# Known patterns as of late 2023 (VERIFY these are still active):
#   - Pre-match events: https://web.bet9ja.com/api/v1/...
#   - Live events: WebSocket or polling endpoint
# ---------------------------------------------------------------------------
BET9JA_PREMATCH_URL = (
    # VERIFY: Open DevTools on https://web.bet9ja.com → Network → XHR
    # Look for requests to /api/v1/odds/ or /SportsBetting/Sports/
    "https://web.bet9ja.com/api/v1/odds/football/prematch"
)
BET9JA_LIVE_URL = (
    # VERIFY: Same process, filter by "live" keyword in Network tab
    "https://web.bet9ja.com/api/v1/odds/football/live"
)


class Bet9jaScraper(BaseScraper):
    """
    Bet9ja scraper using Engine A (Playwright).

    Bet9ja renders odds via JavaScript and sits behind Cloudflare.
    We intercept XHR/Fetch network traffic to extract the raw JSON
    before it's rendered into the DOM, avoiding brittle CSS selectors.

    Fallback: curl_cffi with cached cf_clearance cookie.
    """

    bookmaker_slug = "bet9ja"
    engine_primary = "playwright"

    def __init__(self, redis_client: aioredis.Redis) -> None:
        super().__init__(redis_client)
        self._intercepted_payloads: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Engine A: Playwright network interception
    # ------------------------------------------------------------------

    async def _fetch_with_playwright(self) -> list[OddsPayload]:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError(
                "playwright is not installed. Run: pip install playwright"
            ) from exc

        self._intercepted_payloads = []

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=settings_headless(),
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--disable-features=IsolateOrigins,site-per-process",
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--window-size=1920,1080",
                ],
            )

            context_kwargs: dict[str, Any] = {
                "viewport": {"width": 1920, "height": 1080},
                "user_agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "locale": "en-NG",
                "timezone_id": "Africa/Lagos",
            }

            if self._playwright_proxy:
                context_kwargs["proxy"] = self._playwright_proxy

            # Inject cached Cloudflare cookies if available
            cached_cookies = await self._get_cached_cookies()

            context = await browser.new_context(**context_kwargs)

            if cached_cookies:
                cookie_list = [
                    {"name": k, "value": v, "domain": ".bet9ja.com", "path": "/"}
                    for k, v in cached_cookies.items()
                ]
                await context.add_cookies(cookie_list)
                logger.debug("Injected cached CF cookies", bookmaker=self.bookmaker_slug)

            page = await context.new_page()

            # Route all requests — intercept odds API responses
            await page.route("**/*", self._handle_route)

            try:
                response = await page.goto(
                    "https://web.bet9ja.com",
                    wait_until="networkidle",
                    timeout=30_000,
                )

                # Check for Cloudflare challenge page
                if response and response.status in (403, 503):
                    content = await page.content()
                    if "cf-turnstile" in content or "hcaptcha" in content:
                        logger.warning(
                            "Cloudflare challenge detected, attempting 2captcha solve",
                            bookmaker=self.bookmaker_slug,
                        )
                        await self._handle_cloudflare_challenge(page)

                # Navigate to football section to trigger odds API calls
                # VERIFY: Update selector if Bet9ja changes their nav structure
                try:
                    await page.click('a[href*="football"], a[href*="soccer"]', timeout=5_000)
                    await page.wait_for_load_state("networkidle", timeout=15_000)
                except Exception:
                    logger.warning(
                        "Could not click football nav; proceeding with intercepted data",
                        bookmaker=self.bookmaker_slug,
                    )

                # Extract and cache Cloudflare clearance cookie
                cookies = await context.cookies()
                cf_cookies = {
                    c["name"]: c["value"]
                    for c in cookies
                    if "cf_clearance" in c["name"] or "cf_" in c["name"]
                }
                if cf_cookies:
                    await self._cache_cookies(cf_cookies)

            finally:
                await context.close()
                await browser.close()

        return self._parse_intercepted_payloads()

    async def _handle_route(self, route: Any, request: Any | None = None) -> None:
        """Intercept XHR/Fetch requests and capture odds API responses."""
        # playwright route callback signature: (route, request)
        try:
            req = route.request
            url = req.url

            # VERIFY: These patterns match Bet9ja's API as of late 2023.
            # Update by inspecting Network tab in DevTools.
            is_odds_endpoint = any(
                pattern in url
                for pattern in [
                    "/api/v1/odds",
                    "/getevents",
                    "/SportsBetting",
                    "/GetSportsTree",
                    "/GetEventsByLeague",
                ]
            )

            response = await route.fetch()

            if is_odds_endpoint and response.status == 200:
                try:
                    body = await response.json()
                    self._intercepted_payloads.append(
                        {"url": url, "data": body}
                    )
                    logger.debug(
                        "Intercepted odds response",
                        bookmaker=self.bookmaker_slug,
                        url=url,
                    )
                except Exception as parse_exc:
                    logger.warning(
                        "Failed to parse intercepted response as JSON",
                        url=url,
                        error=str(parse_exc),
                    )

            await route.fulfill(response=response)

        except Exception as exc:
            logger.warning("Route handler error", error=str(exc))
            try:
                await route.continue_()
            except Exception:
                pass

    async def _handle_cloudflare_challenge(self, page: Any) -> None:
        """Attempt to solve Cloudflare Turnstile or hCaptcha via 2captcha."""
        try:
            # Extract sitekey from page
            # VERIFY: Inspect the Cloudflare challenge page source for the
            # data-sitekey attribute on the cf-turnstile div
            sitekey = await page.evaluate("""
                () => {
                    const el = document.querySelector('[data-sitekey]');
                    return el ? el.getAttribute('data-sitekey') : null;
                }
            """)

            if not sitekey:
                logger.warning(
                    "Could not extract captcha sitekey",
                    bookmaker=self.bookmaker_slug,
                )
                return

            page_url = page.url
            token = await self._solve_captcha(sitekey, page_url, "turnstile")

            if token:
                # Inject the solved token into the page
                await page.evaluate(f"""
                    () => {{
                        const tokenEl = document.querySelector('[name="cf-turnstile-response"]');
                        if (tokenEl) tokenEl.value = '{token}';
                        // Also try window callback if present
                        if (window.turnstile) {{
                            window.turnstile.reset();
                        }}
                    }}
                """)
                await page.wait_for_load_state("networkidle", timeout=15_000)
                logger.info(
                    "Cloudflare challenge resolved",
                    bookmaker=self.bookmaker_slug,
                )
        except Exception as exc:
            logger.error(
                "Failed to handle Cloudflare challenge",
                bookmaker=self.bookmaker_slug,
                error=str(exc),
            )

    def _parse_intercepted_payloads(self) -> list[OddsPayload]:
        """
        Parse raw intercepted API responses into OddsPayload objects.

        VERIFY: This parser assumes a generic JSON structure.
        Inspect the actual Bet9ja API response in DevTools → Network → Response
        and update the field paths below to match real keys.

        Typical structure to look for:
        {
          "events": [
            {
              "id": "12345",
              "home": "Team A",
              "away": "Team B",
              "date": "2024-01-15T15:00:00Z",
              "markets": [
                {
                  "type": "1X2",
                  "outcomes": [
                    {"label": "1", "odd": 2.10},
                    {"label": "X", "odd": 3.40},
                    {"label": "2", "odd": 3.60}
                  ]
                }
              ]
            }
          ]
        }
        """
        results: list[OddsPayload] = []

        for intercepted in self._intercepted_payloads:
            data = intercepted.get("data", {})

            # VERIFY: Update "events" key to match actual Bet9ja response root key
            events = data.get("events") or data.get("data") or data.get("results") or []

            if not isinstance(events, list):
                # Some endpoints return a dict with nested lists
                events = self._extract_events_from_response(data)

            for event in events:
                try:
                    event_id = str(event.get("id") or event.get("eventId") or "")
                    home = str(event.get("home") or event.get("homeTeam") or "Unknown")
                    away = str(event.get("away") or event.get("awayTeam") or "Unknown")
                    # VERIFY: Date field name in actual response
                    match_time = str(
                        event.get("date")
                        or event.get("startTime")
                        or event.get("eventDate")
                        or "1970-01-01T00:00:00Z"
                    )
                    is_live = bool(event.get("isLive") or event.get("live") or False)

                    markets = event.get("markets") or event.get("odds") or []
                    for market in markets:
                        market_slug = self._normalise_market_slug(
                            str(market.get("type") or market.get("name") or "1x2")
                        )
                        outcomes = market.get("outcomes") or market.get("selections") or []
                        for outcome_data in outcomes:
                            label = str(
                                outcome_data.get("label")
                                or outcome_data.get("name")
                                or outcome_data.get("selection")
                                or ""
                            ).lower()
                            raw_odd = outcome_data.get("odd") or outcome_data.get("odds") or 0
                            try:
                                decimal_odd = safe_decimal(raw_odd)
                                if decimal_odd <= Decimal("1"):
                                    continue  # skip invalid/suspended odds
                            except ValueError:
                                continue

                            is_suspended = bool(
                                outcome_data.get("isSuspended")
                                or outcome_data.get("suspended")
                                or market.get("isSuspended")
                                or False
                            )

                            results.append(
                                OddsPayload(
                                    bookmaker_slug=self.bookmaker_slug,
                                    external_match_id=event_id,
                                    home_team=home,
                                    away_team=away,
                                    match_time_iso=match_time,
                                    sport_slug="football",
                                    is_live=is_live,
                                    market_slug=market_slug,
                                    outcome=self._normalise_outcome(label),
                                    decimal_odd=decimal_odd,
                                    is_suspended=is_suspended,
                                )
                            )
                except Exception as exc:
                    logger.warning(
                        "Failed to parse event",
                        bookmaker=self.bookmaker_slug,
                        error=str(exc),
                        event_id=event.get("id"),
                    )

        logger.info(
            "Parsed intercepted payloads",
            bookmaker=self.bookmaker_slug,
            events=len(self._intercepted_payloads),
            odds_rows=len(results),
        )
        return results

    def _extract_events_from_response(self, data: dict[str, Any]) -> list[dict]:
        """Recursively search for a list of event objects in the response."""
        for value in data.values():
            if isinstance(value, list) and len(value) > 0:
                if isinstance(value[0], dict) and (
                    "home" in value[0] or "homeTeam" in value[0] or "id" in value[0]
                ):
                    return value
            elif isinstance(value, dict):
                result = self._extract_events_from_response(value)
                if result:
                    return result
        return []

    # ------------------------------------------------------------------
    # Engine B: curl_cffi fallback (direct API with cached CF cookies)
    # ------------------------------------------------------------------

    async def _fetch_with_curl_cffi(self) -> list[OddsPayload]:
        try:
            from curl_cffi.requests import AsyncSession
        except ImportError as exc:
            raise RuntimeError(
                "curl_cffi not installed. Run: pip install curl-cffi"
            ) from exc

        # VERIFY: Confirm this endpoint is still active by checking Network tab
        # on https://web.bet9ja.com with DevTools open
        prematch_url = BET9JA_PREMATCH_URL

        cookies = await self._get_cached_cookies() or {}
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-NG,en;q=0.9",
            "Referer": "https://web.bet9ja.com/",
            "Origin": "https://web.bet9ja.com",
        }

        payloads: list[OddsPayload] = []

        try:
            async with AsyncSession(impersonate="chrome120") as session:
                resp = await session.get(
                    prematch_url,
                    headers=headers,
                    cookies=cookies,
                    timeout=settings_timeout(),
                    proxies=self._proxy_config or {},
                )

                if resp.status_code == 403:
                    logger.warning(
                        "Got 403 from Bet9ja curl_cffi — CF cookie may be expired",
                        bookmaker=self.bookmaker_slug,
                    )
                    await self._invalidate_cookie_cache()
                    raise RuntimeError("403 Cloudflare block — re-run Playwright to refresh cookies")

                resp.raise_for_status()
                self._intercepted_payloads = [{"url": prematch_url, "data": resp.json()}]
                payloads = self._parse_intercepted_payloads()

        except Exception as exc:
            logger.error(
                "curl_cffi fetch failed",
                bookmaker=self.bookmaker_slug,
                error=str(exc),
            )
            raise

        return payloads

    # ------------------------------------------------------------------
    # Normalisation helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _normalise_market_slug(raw: str) -> str:
        mapping = {
            "1x2": "1x2",
            "match result": "1x2",
            "over/under": "ou_2_5",
            "over under": "ou_2_5",
            "o/u": "ou_2_5",
            "btts": "btts",
            "both teams to score": "btts",
            "double chance": "double_chance",
            "asian handicap": "asian_hcap",
        }
        return mapping.get(raw.lower().strip(), raw.lower().replace(" ", "_"))

    @staticmethod
    def _normalise_outcome(raw: str) -> str:
        mapping = {
            "1": "home",
            "home": "home",
            "w1": "home",
            "x": "draw",
            "draw": "draw",
            "2": "away",
            "away": "away",
            "w2": "away",
            "over": "over",
            "under": "under",
            "yes": "yes",
            "no": "no",
        }
        return mapping.get(raw.lower().strip(), raw.lower())


# ---------------------------------------------------------------------------
# Module-level helpers (avoid circular import with settings singleton)
# ---------------------------------------------------------------------------

def settings_headless() -> bool:
    from core.config import get_settings
    return get_settings().playwright_headless


def settings_timeout() -> int:
    from core.config import get_settings
    return get_settings().scraper_timeout_seconds
