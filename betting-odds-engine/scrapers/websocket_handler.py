# scrapers/websocket_handler.py
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any, Callable

import redis.asyncio as aioredis
import websockets
from loguru import logger

from core.config import get_settings
from core.metrics import redis_pubsub_messages_total

settings = get_settings()


# ---------------------------------------------------------------------------
# Generic WebSocket → Redis Pub/Sub bridge
# ---------------------------------------------------------------------------

class WebSocketHandler:
    """
    Maintains a persistent WebSocket connection to a bookmaker's live-odds
    stream and republishes parsed frames to Redis Pub/Sub so FastAPI SSE
    endpoints can forward them to clients without polling.

    Usage:
        handler = WebSocketHandler(
            url="wss://...",
            bookmaker_slug="sportybet",
            redis_client=redis_client,
            frame_parser=parse_fn,
            subscribe_messages=[json.dumps({"type": "subscribe", "sport": "football"})],
        )
        await handler.run_forever()  # called from Celery worker or asyncio task
    """

    def __init__(
        self,
        *,
        url: str,
        bookmaker_slug: str,
        redis_client: aioredis.Redis,
        frame_parser: Callable[[bytes | str], list[dict[str, Any]]],
        subscribe_messages: list[str] | None = None,
        reconnect_delay_seconds: float = 5.0,
        max_reconnect_delay_seconds: float = 60.0,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self._url = url
        self._bookmaker_slug = bookmaker_slug
        self._redis = redis_client
        self._frame_parser = frame_parser
        self._subscribe_messages = subscribe_messages or []
        self._reconnect_delay = reconnect_delay_seconds
        self._max_reconnect_delay = max_reconnect_delay_seconds
        self._extra_headers = extra_headers or {}
        self._running = False
        self._channel = settings.redis_pubsub_channel

    async def run_forever(self) -> None:
        """Connect, stream, and automatically reconnect on failure."""
        self._running = True
        delay = self._reconnect_delay

        while self._running:
            try:
                await self._connect_and_stream()
                delay = self._reconnect_delay  # reset backoff on clean exit
            except (websockets.ConnectionClosedError, websockets.ConnectionClosedOK):
                logger.warning(
                    "WebSocket connection closed, reconnecting",
                    bookmaker=self._bookmaker_slug,
                    delay=delay,
                )
            except Exception as exc:
                logger.error(
                    "WebSocket error",
                    bookmaker=self._bookmaker_slug,
                    error=str(exc),
                    reconnect_in=delay,
                )

            if not self._running:
                break

            await asyncio.sleep(delay)
            delay = min(delay * 2, self._max_reconnect_delay)

    async def stop(self) -> None:
        self._running = False

    async def _connect_and_stream(self) -> None:
        default_headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        }
        headers = {**default_headers, **self._extra_headers}

        async with websockets.connect(
            self._url,
            extra_headers=headers,
            ping_interval=20,
            ping_timeout=10,
            close_timeout=10,
            max_size=10 * 1024 * 1024,  # 10 MB max frame
        ) as ws:
            logger.info(
                "WebSocket connected",
                bookmaker=self._bookmaker_slug,
                url=self._url,
            )

            # Send subscription messages
            for msg in self._subscribe_messages:
                await ws.send(msg)
                logger.debug(
                    "Sent WS subscribe message",
                    bookmaker=self._bookmaker_slug,
                    msg=msg[:120],
                )

            # Stream frames
            async for raw_frame in ws:
                if not self._running:
                    break
                await self._process_frame(raw_frame)

    async def _process_frame(self, raw_frame: bytes | str) -> None:
        """Parse a frame and publish each resulting payload to Redis."""
        try:
            payloads = self._frame_parser(raw_frame)
        except Exception as exc:
            logger.warning(
                "Frame parse error",
                bookmaker=self._bookmaker_slug,
                error=str(exc),
            )
            return

        if not payloads:
            return

        try:
            pipe = self._redis.pipeline()
            for payload in payloads:
                pipe.publish(self._channel, json.dumps(payload))
            await pipe.execute()
            redis_pubsub_messages_total.labels(channel=self._channel).inc(len(payloads))
            logger.debug(
                "Published WS frame payloads to Redis",
                bookmaker=self._bookmaker_slug,
                count=len(payloads),
            )
        except Exception as exc:
            logger.error(
                "Redis publish failed",
                bookmaker=self._bookmaker_slug,
                error=str(exc),
            )


# ---------------------------------------------------------------------------
# Factory: 1win WebSocket handler
#
# VERIFY: Find the correct WebSocket URL for 1win by:
# 1. Opening https://1win.ng in Chrome
# 2. DevTools → Network → WS tab
# 3. Reload the page and click on the active WS connection
# 4. Check "Headers" tab for the exact URL and any required auth headers
# 5. Check "Messages" tab for the subscribe frame format
# ---------------------------------------------------------------------------

ONEWIN_WS_URL = "wss://1win.ng/ws/live"  # VERIFY — see instructions above


def _onewin_frame_parser(raw: bytes | str) -> list[dict[str, Any]]:
    """
    Parse 1win WebSocket frames into normalised dicts.

    VERIFY: Inspect actual frame payloads in DevTools → Network → WS → Messages.
    Update field paths to match real 1win frame schema.

    Expected frame (verify):
    {
      "action": "odds_change",
      "data": {
        "eventId": "12345",
        "homeTeam": "Arsenal",
        "awayTeam": "Chelsea",
        "markets": [
          {
            "type": "1X2",
            "selections": [
              {"name": "1", "odds": 2.15, "suspended": false},
              {"name": "X", "odds": 3.30},
              {"name": "2", "odds": 3.50}
            ]
          }
        ]
      }
    }
    """
    try:
        if isinstance(raw, bytes):
            frame = json.loads(raw.decode("utf-8"))
        else:
            frame = json.loads(raw)
    except json.JSONDecodeError:
        return []

    # VERIFY: action/type field that signals odds data
    action = frame.get("action") or frame.get("type") or ""
    if action not in ("odds_change", "update", "market_update", "live_update"):
        return []

    data = frame.get("data") or frame
    event_id = str(data.get("eventId") or data.get("id") or "")
    home = str(data.get("homeTeam") or data.get("home") or "Unknown")
    away = str(data.get("awayTeam") or data.get("away") or "Unknown")
    match_time = str(data.get("startTime") or data.get("date") or "1970-01-01T00:00:00Z")

    results: list[dict[str, Any]] = []
    for market in data.get("markets") or []:
        market_type = str(market.get("type") or market.get("name") or "1x2")
        for sel in market.get("selections") or market.get("outcomes") or []:
            raw_odd = sel.get("odds") or sel.get("odd") or sel.get("price") or 0
            label = str(sel.get("name") or sel.get("label") or sel.get("desc") or "")
            try:
                from decimal import Decimal
                from core.math_engine import safe_decimal
                decimal_odd = safe_decimal(raw_odd)
                if decimal_odd <= Decimal("1"):
                    continue
            except ValueError:
                continue

            results.append({
                "bookmaker_slug": "1win",
                "external_match_id": event_id,
                "home_team": home,
                "away_team": away,
                "match_time_iso": match_time,
                "sport_slug": "football",
                "is_live": True,
                "market_slug": market_type.lower().replace(" ", "_"),
                "outcome": label.lower(),
                "decimal_odd": str(decimal_odd),
                "is_suspended": bool(sel.get("suspended") or False),
            })

    return results


def build_1win_ws_handler(redis_client: aioredis.Redis) -> WebSocketHandler:
    return WebSocketHandler(
        url=ONEWIN_WS_URL,
        bookmaker_slug="1win",
        redis_client=redis_client,
        frame_parser=_onewin_frame_parser,
        subscribe_messages=[
            # VERIFY: Use actual subscribe message observed in DevTools
            json.dumps({"action": "subscribe", "sport": "football", "market": "live"})
        ],
        extra_headers={
            "Origin": "https://1win.ng",
            "Referer": "https://1win.ng/",
        },
    )
