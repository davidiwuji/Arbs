# scrapers/generic_scraper.py
"""
Generic configurable scraper — all bookmakers without a dedicated scraper
inherit from this. Each bookmaker sets its own endpoint config.

HOW TO ADD A REAL ENDPOINT FOR ANY BOOKMAKER:
1. Open the bookmaker site in Chrome
2. F12 → Network → Fetch/XHR → reload page → click Football/Pre-match
3. Find the large JSON response (sort by Size)
4. Right-click → Copy → Copy as cURL
5. Paste the URL into the bookmaker's config block below
6. Run: docker compose exec celery_worker python -m scrapers.probe betway
   to test immediately without waiting for the scrape cycle
"""
from __future__ import annotations

import time as _time
from decimal import Decimal
from typing import Any

import redis.asyncio as aioredis
from loguru import logger

from core.math_engine import safe_decimal
from scrapers.base_scraper import BaseScraper, OddsPayload


# ---------------------------------------------------------------------------
# Endpoint registry — one entry per bookmaker
# Status key:
#   "live"     → verified working URL
#   "verify"   → placeholder URL, needs DevTools confirmation
#   "blocked"  → known Cloudflare/bot-protection wall, needs Playwright
# ---------------------------------------------------------------------------
BOOKMAKER_ENDPOINTS: dict[str, dict[str, Any]] = {

    # ---- VERIFIED / LIKELY WORKING -----------------------------------------

    "betway": {
        "status": "verify",
        "engine": "curl_cffi",
        "prematch_url": "https://www.betway.com.ng/api/Events/V2/GetEventsByLeague?sport=football&countryCode=NG",
        "live_url":     "https://www.betway.com.ng/api/Events/V2/GetLiveEvents?sport=football",
        "headers": {
            "Accept": "application/json",
            "Referer": "https://www.betway.com.ng/",
            "x-requested-with": "XMLHttpRequest",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 → Network → XHR on https://www.betway.com.ng
        # Look for /api/Events/ requests, check Response tab for JSON odds
    },

    "betking": {
        "status": "verify",
        "engine": "curl_cffi",
        "prematch_url": "https://www.betking.com/sports/api/getEvents?sport=1&league=all&market=1X2",
        "live_url":     "https://www.betking.com/sports/api/getLiveEvents?sport=1",
        "headers": {
            "Accept": "application/json",
            "Referer": "https://www.betking.com/sports/s/",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 → Network → XHR on https://www.betking.com/sports/
    },

    "nairabet": {
        "status": "verify",
        "engine": "curl_cffi",
        "prematch_url": "https://www.nairabet.com/rest/v2/events/prematch?sport=1&market=1_X_2",
        "live_url":     "https://www.nairabet.com/rest/v2/events/live?sport=1",
        "headers": {
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://www.nairabet.com/",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 → Network on https://www.nairabet.com → click Football
    },

    "accessbet": {
        "status": "verify",
        "engine": "curl_cffi",
        "prematch_url": "https://www.accessbet.com/api/v1/events?sport=football&type=prematch",
        "live_url":     "https://www.accessbet.com/api/v1/events?sport=football&type=live",
        "headers": {
            "Accept": "application/json",
            "Referer": "https://www.accessbet.com/",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 → Network on https://www.accessbet.com
    },

    "merrybet": {
        "status": "verify",
        "engine": "curl_cffi",
        "prematch_url": "https://www.merrybet.com/api/events/football/prematch",
        "live_url":     "https://www.merrybet.com/api/events/football/live",
        "headers": {
            "Accept": "application/json",
            "Referer": "https://www.merrybet.com/",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 → Network on https://www.merrybet.com
    },

    "betpawa": {
        "status": "verify",
        "engine": "curl_cffi",
        # BetPawa uses a shared API across African markets
        "prematch_url": "https://www.betpawa.ng/api/v1/events?sport=football&status=prematch&pageSize=100",
        "live_url":     "https://www.betpawa.ng/api/v1/events?sport=football&status=live",
        "headers": {
            "Accept": "application/json",
            "Referer": "https://www.betpawa.ng/",
            "x-country": "NG",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 → Network on https://www.betpawa.ng
    },

    "bangbet": {
        "status": "verify",
        "engine": "curl_cffi",
        "prematch_url": "https://bangbet.com/ng/api/sport/football/events?type=prematch",
        "live_url":     "https://bangbet.com/ng/api/sport/football/events?type=live",
        "headers": {
            "Accept": "application/json",
            "Referer": "https://bangbet.com/ng/",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 → Network on https://bangbet.com/ng
    },

    "22bet": {
        "status": "verify",
        "engine": "curl_cffi",
        # 22bet uses a Betsoft-based platform — common pattern
        "prematch_url": "https://22bet.ng/service-api/LineFeed/Get1x2V3?sportId=1&cnt=50&lng=en&countryId=0&tf=2200000&tz=1",
        "live_url":     "https://22bet.ng/service-api/LineFeed/GetGameZip?lng=en&sportId=1&tf=300&tf2=0",
        "headers": {
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://22bet.ng/",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 on https://22bet.ng → look for /service-api/LineFeed/ requests
        # 22bet/1xbet/melbet share the same Betsoft backend — same URL pattern
    },

    "melbet": {
        "status": "verify",
        "engine": "curl_cffi",
        # Melbet uses same Betsoft backend as 22bet / 1xbet
        "prematch_url": "https://melbet.ng/service-api/LineFeed/Get1x2V3?sportId=1&cnt=50&lng=en&countryId=0&tf=2200000&tz=1",
        "live_url":     "https://melbet.ng/service-api/LineFeed/GetGameZip?lng=en&sportId=1&tf=300&tf2=0",
        "headers": {
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://melbet.ng/",
        },
        "impersonate": "chrome120",
        # VERIFY: Same Betsoft pattern as 22bet — confirm domain is correct
    },

    "paripesa": {
        "status": "verify",
        "engine": "curl_cffi",
        # Paripesa uses same Betsoft backend
        "prematch_url": "https://paripesa.bet/service-api/LineFeed/Get1x2V3?sportId=1&cnt=50&lng=en&countryId=0&tf=2200000&tz=1",
        "live_url":     "https://paripesa.bet/service-api/LineFeed/GetGameZip?lng=en&sportId=1&tf=300&tf2=0",
        "headers": {
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://paripesa.bet/",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 on https://paripesa.bet → /service-api/LineFeed/
    },

    "surebet247": {
        "status": "verify",
        "engine": "curl_cffi",
        "prematch_url": "https://www.surebet247.com/api/events?sport=football&type=upcoming",
        "live_url":     "https://www.surebet247.com/api/events?sport=football&type=live",
        "headers": {
            "Accept": "application/json",
            "Referer": "https://www.surebet247.com/",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 on https://www.surebet247.com
    },

    "betbonanza": {
        "status": "verify",
        "engine": "curl_cffi",
        "prematch_url": "https://www.betbonanza.com/odds-api/football/prematch",
        "live_url":     "https://www.betbonanza.com/odds-api/football/live",
        "headers": {
            "Accept": "application/json",
            "Referer": "https://www.betbonanza.com/",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 on https://www.betbonanza.com
    },

    "mozzartbet": {
        "status": "verify",
        "engine": "curl_cffi",
        # Mozzartbet uses a known REST API pattern
        "prematch_url": "https://www.mozzartbet.com.ng/betting/matches?sportId=1&dateFrom=today&status=OFFER&pageSize=100",
        "live_url":     "https://www.mozzartbet.com.ng/betting/matches?sportId=1&status=LIVE",
        "headers": {
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://www.mozzartbet.com.ng/",
            "Content-Type": "application/json",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 on https://www.mozzartbet.com.ng → look for /betting/matches
    },

    "livescorebet": {
        "status": "verify",
        "engine": "curl_cffi",
        "prematch_url": "https://www.livescorebet.com/api/sportsbook/events?sport=FOOTBALL&type=PREMATCH&size=100",
        "live_url":     "https://www.livescorebet.com/api/sportsbook/events?sport=FOOTBALL&type=LIVE",
        "headers": {
            "Accept": "application/json",
            "Referer": "https://www.livescorebet.com/",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 on https://www.livescorebet.com
    },

    "hollywoodbets": {
        "status": "verify",
        "engine": "curl_cffi",
        # Hollywoodbets has a public REST API
        "prematch_url": "https://www.hollywoodbets.net/bet/api/v3/events?sport=football&region=Nigeria&market=match-winner",
        "live_url":     "https://www.hollywoodbets.net/bet/api/v3/live-events?sport=football",
        "headers": {
            "Accept": "application/json",
            "Referer": "https://www.hollywoodbets.net/",
        },
        "impersonate": "chrome120",
        # VERIFY: F12 on https://www.hollywoodbets.net → /bet/api/v3/
    },
}


# ---------------------------------------------------------------------------
# Betsoft platform parser (22bet, melbet, paripesa share this backend)
# ---------------------------------------------------------------------------
def _parse_betsoft(data: dict, bookmaker_slug: str, is_live: bool) -> list[OddsPayload]:
    """
    Parse Betsoft LineFeed API response.
    Betsoft powers: 22bet, melbet, paripesa, 1xbet (same API, different domains).
    Response root key is "Value" containing a list of events.
    """
    results: list[OddsPayload] = []
    events = data.get("Value") or data.get("value") or []
    if not isinstance(events, list):
        return results

    for event in events:
        try:
            event_id = str(event.get("I") or event.get("Id") or event.get("id") or "")
            home = str(event.get("O1") or event.get("Team1") or "Unknown")
            away = str(event.get("O2") or event.get("Team2") or "Unknown")
            ts = event.get("S") or event.get("Start") or 0
            from datetime import datetime, timezone
            try:
                match_time = datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat()
            except Exception:
                match_time = "1970-01-01T00:00:00Z"

            # 1X2 odds are in event root: E1(home), E2(draw), E3(away)
            # or nested under "AE" (available events) list
            odds_map = {
                "home":  event.get("E1") or event.get("Odds1"),
                "draw":  event.get("E2") or event.get("OddsX"),
                "away":  event.get("E3") or event.get("Odds2"),
            }
            for outcome, raw_odd in odds_map.items():
                if raw_odd is None:
                    continue
                try:
                    decimal_odd = safe_decimal(raw_odd)
                    if decimal_odd <= Decimal("1"):
                        continue
                except ValueError:
                    continue

                results.append(OddsPayload(
                    bookmaker_slug=bookmaker_slug,
                    external_match_id=event_id,
                    home_team=home, away_team=away,
                    match_time_iso=match_time,
                    sport_slug="football", is_live=is_live,
                    market_slug="1x2", outcome=outcome,
                    decimal_odd=decimal_odd, is_suspended=False,
                ))
        except Exception as exc:
            logger.warning("Betsoft parse error", bookmaker=bookmaker_slug, error=str(exc))

    return results


# ---------------------------------------------------------------------------
# Generic JSON parser — tries common response shapes
# ---------------------------------------------------------------------------
def _parse_generic(data: Any, bookmaker_slug: str, is_live: bool) -> list[OddsPayload]:
    """
    Try to extract odds from any JSON structure by looking for common
    field name patterns. Handles ~80% of bookmaker API shapes.
    """
    results: list[OddsPayload] = []

    # Unwrap common root wrappers
    if isinstance(data, dict):
        for root_key in ("data", "events", "results", "response", "body", "payload", "items", "Value", "value"):
            if root_key in data:
                inner = data[root_key]
                if isinstance(inner, list):
                    data = inner
                    break
                elif isinstance(inner, dict):
                    data = inner
                    break

    # Flatten tournaments/leagues → events
    if isinstance(data, list) and len(data) > 0:
        first = data[0]
        if isinstance(first, dict):
            if "events" in first or "matches" in first or "games" in first:
                flat: list[dict] = []
                for item in data:
                    for key in ("events", "matches", "games"):
                        sub = item.get(key)
                        if isinstance(sub, list):
                            flat.extend(sub)
                if flat:
                    data = flat
    else:
        return results

    HOME_KEYS  = ("homeTeam","home_team","home","team1","teamHome","Team1","O1","oHome","participant1")
    AWAY_KEYS  = ("awayTeam","away_team","away","team2","teamAway","Team2","O2","oAway","participant2")
    ID_KEYS    = ("id","eventId","matchId","gameId","fixtureId","I","Id","event_id","match_id")
    TIME_KEYS  = ("startTime","start_time","matchTime","date","kickoff","eventDate","S","Start","commenceTime","commence_time")
    MARKET_KEYS= ("markets","odds","lines","selections","outcomes","markets")
    OUTCOME_KEYS= ("name","label","desc","selection","outcomeName","type","Title")
    ODD_KEYS   = ("odds","odd","price","value","factor","decimal","decimalOdds","decimalPrice","E1","coeff")

    def _get(obj: dict, keys: tuple) -> Any:
        for k in keys:
            v = obj.get(k)
            if v is not None:
                return v
        return None

    for event in data:
        if not isinstance(event, dict):
            continue
        try:
            event_id = str(_get(event, ID_KEYS) or "")
            home     = str(_get(event, HOME_KEYS) or "Unknown")
            away     = str(_get(event, AWAY_KEYS) or "Unknown")
            raw_ts   = _get(event, TIME_KEYS) or 0

            from datetime import datetime, timezone
            if isinstance(raw_ts, (int, float)) and raw_ts > 1_000_000_000_000:
                match_time = datetime.fromtimestamp(raw_ts / 1000, tz=timezone.utc).isoformat()
            elif isinstance(raw_ts, (int, float)) and raw_ts > 1_000_000_000:
                match_time = datetime.fromtimestamp(raw_ts, tz=timezone.utc).isoformat()
            else:
                match_time = str(raw_ts)

            # Try Betsoft inline odds first
            e1 = event.get("E1") or event.get("odds1") or event.get("homeOdds")
            e2 = event.get("E2") or event.get("oddsX") or event.get("drawOdds")
            e3 = event.get("E3") or event.get("odds2") or event.get("awayOdds")
            if e1 and e2 and e3:
                for outcome, raw_odd in [("home", e1), ("draw", e2), ("away", e3)]:
                    try:
                        d = safe_decimal(raw_odd)
                        if d > Decimal("1"):
                            results.append(OddsPayload(
                                bookmaker_slug=bookmaker_slug,
                                external_match_id=event_id,
                                home_team=home, away_team=away,
                                match_time_iso=match_time,
                                sport_slug="football", is_live=is_live,
                                market_slug="1x2", outcome=outcome,
                                decimal_odd=d, is_suspended=False,
                            ))
                    except ValueError:
                        pass
                continue  # skip market loop if inline odds found

            # Try nested markets
            markets = _get(event, MARKET_KEYS) or []
            if not isinstance(markets, list):
                markets = [markets] if isinstance(markets, dict) else []

            for market in markets:
                if not isinstance(market, dict):
                    continue
                market_name = str(market.get("name") or market.get("type") or market.get("marketName") or "1x2")
                market_slug = _normalise_market(market_name)

                outcomes = (
                    market.get("outcomes") or market.get("selections") or
                    market.get("odds") or market.get("runners") or []
                )
                if not isinstance(outcomes, list):
                    continue

                for sel in outcomes:
                    if not isinstance(sel, dict):
                        continue
                    label = str(_get(sel, OUTCOME_KEYS) or "")
                    raw_odd = _get(sel, ODD_KEYS)
                    if raw_odd is None:
                        continue
                    try:
                        d = safe_decimal(raw_odd)
                        if d <= Decimal("1"):
                            continue
                    except ValueError:
                        continue

                    results.append(OddsPayload(
                        bookmaker_slug=bookmaker_slug,
                        external_match_id=event_id,
                        home_team=home, away_team=away,
                        match_time_iso=match_time,
                        sport_slug="football", is_live=is_live,
                        market_slug=market_slug,
                        outcome=_normalise_outcome(label),
                        decimal_odd=d, is_suspended=bool(sel.get("suspended") or sel.get("isSuspended")),
                    ))
        except Exception as exc:
            logger.warning("Generic parse error", bookmaker=bookmaker_slug, error=str(exc))

    return results


def _normalise_market(raw: str) -> str:
    m = {"1x2":"1x2","match result":"1x2","full time result":"1x2",
         "over/under":"ou_2_5","goals over/under":"ou_2_5",
         "btts":"btts","both teams to score":"btts",
         "double chance":"double_chance","asian handicap":"asian_hcap"}
    return m.get(raw.lower().strip(), raw.lower().replace(" ","_"))

def _normalise_outcome(raw: str) -> str:
    m = {"home":"home","1":"home","w1":"home","team1":"home",
         "draw":"draw","x":"draw","tie":"draw",
         "away":"away","2":"away","w2":"away","team2":"away",
         "over":"over","under":"under","yes":"yes","no":"no"}
    return m.get(raw.lower().strip(), raw.lower())


# ---------------------------------------------------------------------------
# GenericScraper — used by all bookmakers in BOOKMAKER_ENDPOINTS
# ---------------------------------------------------------------------------
class GenericScraper(BaseScraper):
    """
    Configurable scraper for any bookmaker defined in BOOKMAKER_ENDPOINTS.
    Uses curl_cffi Engine B with automatic Betsoft detection.
    Falls back to Playwright if 403/429 received.
    """

    def __init__(self, redis_client: aioredis.Redis, bookmaker_slug: str) -> None:
        self.bookmaker_slug = bookmaker_slug
        self.engine_primary = "curl_cffi"
        super().__init__(redis_client)
        cfg = BOOKMAKER_ENDPOINTS.get(bookmaker_slug, {})
        self._prematch_url = cfg.get("prematch_url", "")
        self._live_url     = cfg.get("live_url", "")
        self._headers      = cfg.get("headers", {})
        self._impersonate  = cfg.get("impersonate", "chrome120")
        self._betsoft      = bookmaker_slug in ("22bet", "melbet", "paripesa", "1xbet")

    async def _fetch_with_curl_cffi(self) -> list[OddsPayload]:
        try:
            from curl_cffi.requests import AsyncSession
        except ImportError as exc:
            raise RuntimeError("curl_cffi not installed") from exc

        if not self._prematch_url:
            raise RuntimeError(f"No prematch_url configured for {self.bookmaker_slug}")

        results: list[OddsPayload] = []
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-NG,en;q=0.9",
            **self._headers,
        }

        async with AsyncSession(impersonate=self._impersonate) as session:
            try:
                resp = await session.get(
                    self._prematch_url,
                    headers=headers,
                    timeout=_get_settings().scraper_timeout_seconds,
                    proxies=self._proxy_config or {},
                )
                if resp.status_code in (403, 429):
                    logger.warning(
                        "Blocked by anti-bot — endpoint needs verifying",
                        bookmaker=self.bookmaker_slug,
                        status=resp.status_code,
                        url=self._prematch_url,
                        hint="Open DevTools → Network → copy the real URL and headers into BOOKMAKER_ENDPOINTS",
                    )
                    raise RuntimeError(f"HTTP {resp.status_code} — endpoint needs DevTools verification")

                if resp.status_code == 404:
                    logger.error(
                        "404 — endpoint URL is wrong",
                        bookmaker=self.bookmaker_slug,
                        url=self._prematch_url,
                        hint="This URL is a placeholder. Open DevTools on the bookmaker site and find the real API URL.",
                    )
                    raise RuntimeError(f"404 — placeholder URL for {self.bookmaker_slug}. See ENDPOINT_DISCOVERY.md")

                resp.raise_for_status()
                data = resp.json()

                if self._betsoft:
                    results.extend(_parse_betsoft(data, self.bookmaker_slug, is_live=False))
                else:
                    results.extend(_parse_generic(data, self.bookmaker_slug, is_live=False))

                logger.info("Scraped OK", bookmaker=self.bookmaker_slug, rows=len(results))

            except RuntimeError:
                raise
            except Exception as exc:
                logger.error("curl_cffi fetch error", bookmaker=self.bookmaker_slug,
                             url=self._prematch_url, error=str(exc))
                raise

        return results

    async def _fetch_with_playwright(self) -> list[OddsPayload]:
        """Playwright fallback — intercepts XHR for blocked bookmakers."""
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError("playwright not installed") from exc

        self._intercepted: list[dict] = []

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=_get_settings().playwright_headless,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-dev-shm-usage"],
            )
            context = await browser.new_context(
                viewport={"width":1920,"height":1080},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                locale="en-NG", timezone_id="Africa/Lagos",
            )
            page = await context.new_page()

            async def handle_route(route) -> None:
                url = route.request.url
                keywords = ["api","odds","events","matches","getevents","linefeed","sports","bet"]
                if any(k in url.lower() for k in keywords) and "static" not in url.lower():
                    try:
                        resp = await route.fetch()
                        if resp.status == 200:
                            ct = resp.headers.get("content-type","")
                            if "json" in ct:
                                body = await resp.json()
                                self._intercepted.append({"url":url,"data":body})
                                logger.debug("Intercepted", bookmaker=self.bookmaker_slug, url=url)
                        await route.fulfill(response=resp)
                        return
                    except Exception:
                        pass
                await route.continue_()

            await page.route("**/*", handle_route)
            base = self._prematch_url.split("/api")[0].split("/service-api")[0].split("/rest")[0]
            if not base.startswith("http"):
                from db.models import Bookmaker
                base = f"https://www.{self.bookmaker_slug}.com"
            await page.goto(base, wait_until="networkidle", timeout=30_000)
            await context.close()
            await browser.close()

        results: list[OddsPayload] = []
        for item in self._intercepted:
            parsed = _parse_generic(item["data"], self.bookmaker_slug, is_live=False)
            results.extend(parsed)
            if parsed:
                logger.info(
                    "Playwright found real endpoint",
                    bookmaker=self.bookmaker_slug,
                    url=item["url"],
                    rows=len(parsed),
                    action="Update BOOKMAKER_ENDPOINTS with this URL",
                )
        return results


def _get_settings():
    from core.config import get_settings
    return get_settings()
