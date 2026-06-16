# core/metrics.py
from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

# ---------------------------------------------------------------------------
# Scraper metrics
# ---------------------------------------------------------------------------

scraper_latency_seconds = Histogram(
    name="scraper_latency_seconds",
    documentation="Time taken for a scraper to complete one full fetch cycle",
    labelnames=["bookmaker", "engine"],  # engine: playwright | curl_cffi | websocket
    buckets=(0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0),
)

scraper_errors_total = Counter(
    name="scraper_errors_total",
    documentation="Total number of scraper fetch errors",
    labelnames=["bookmaker", "error_type"],  # error_type: timeout | http_error | parse_error | captcha
)

cloudflare_bypass_success_total = Counter(
    name="cloudflare_bypass_success_total",
    documentation="Number of successful Cloudflare/bot-protection bypass attempts",
    labelnames=["bookmaker", "method"],  # method: cookie_cache | 2captcha | tls_fingerprint
)

cloudflare_bypass_failure_total = Counter(
    name="cloudflare_bypass_failure_total",
    documentation="Number of failed Cloudflare bypass attempts",
    labelnames=["bookmaker"],
)

# ---------------------------------------------------------------------------
# Odds / arbitrage metrics
# ---------------------------------------------------------------------------

active_surebets_count = Gauge(
    name="active_surebets_count",
    documentation="Current number of live arbitrage opportunities detected",
    labelnames=["sport"],
)

odds_snapshots_ingested_total = Counter(
    name="odds_snapshots_ingested_total",
    documentation="Total odds snapshots written to the database",
    labelnames=["bookmaker", "market_type"],  # market_type: prematch | live
)

odds_staleness_seconds = Gauge(
    name="odds_staleness_seconds",
    documentation="Seconds since the last successful odds update per bookmaker",
    labelnames=["bookmaker"],
)

# ---------------------------------------------------------------------------
# API metrics
# ---------------------------------------------------------------------------

api_requests_total = Counter(
    name="api_requests_total",
    documentation="Total HTTP requests handled by the API",
    labelnames=["method", "endpoint", "status_code"],
)

sse_connections_active = Gauge(
    name="sse_connections_active",
    documentation="Number of currently active Server-Sent Events connections",
)

redis_pubsub_messages_total = Counter(
    name="redis_pubsub_messages_total",
    documentation="Total messages received from Redis Pub/Sub",
    labelnames=["channel"],
)
