# Betting Odds Engine

Real-time sports betting odds aggregation and arbitrage detection API targeting Nigerian bookmakers: **Bet9ja, SportyBet, BetKing, 1xBet Nigeria, NairaBet, 1win**.

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                        Docker Stack                             │
│                                                                 │
│  ┌──────────┐   ┌──────────────┐   ┌──────────────────────┐   │
│  │ FastAPI  │   │Celery Worker │   │    Celery Beat       │   │
│  │  :8000   │   │ (gevent 500) │   │  (periodic tasks)   │   │
│  └────┬─────┘   └──────┬───────┘   └──────────────────────┘   │
│       │                │                                        │
│  ┌────▼────────────────▼─────────────────────┐                 │
│  │              Redis :6379                  │                 │
│  │  • Celery broker/backend                  │                 │
│  │  • Odds Pub/Sub channel                   │                 │
│  │  • Cookie cache (CF bypass)               │                 │
│  │  • Rate limiting                          │                 │
│  │  • Arbitrage result cache                 │                 │
│  └───────────────────────────────────────────┘                 │
│                                                                 │
│  ┌───────────────────────────────────────────┐                 │
│  │           PostgreSQL :5432                │                 │
│  │  • odds_snapshot (range-partitioned)      │                 │
│  │  • match, bookmaker, market_type          │                 │
│  └───────────────────────────────────────────┘                 │
└─────────────────────────────────────────────────────────────────┘

Scraper Engines:
  Engine A — patchright (Playwright) : Bet9ja, 1xBet (Cloudflare bypass)
  Engine B — curl_cffi (TLS spoof)   : BetKing, NairaBet (direct API)
  Engine C — websockets              : SportyBet, 1win (live streaming)
```

---

## Step-by-Step Execution Guide

### Prerequisites

- Docker ≥ 24.0 and Docker Compose v2
- Git
- 4 GB RAM minimum (8 GB recommended for Playwright workers)
- (Optional) [2captcha](https://2captcha.com) API key for Cloudflare bypass

---

### 1. Clone and configure

```bash
git clone <your-repo-url> betting-odds-engine
cd betting-odds-engine

# Copy environment template
cp .env.example .env
```

Open `.env` and set **at minimum** these values:

```env
SECRET_KEY=<generate with: python -c "import secrets; print(secrets.token_hex(32))">
POSTGRES_PASSWORD=<strong-password>
REDIS_PASSWORD=<strong-password>
TWOCAPTCHA_API_KEY=<your-key-or-leave-blank>
```

The `DATABASE_URL`, `REDIS_URL`, `CELERY_BROKER_URL`, and `CELERY_RESULT_BACKEND`
will automatically use the passwords you set above — just make sure they match:

```env
DATABASE_URL=postgresql+asyncpg://odds_user:<POSTGRES_PASSWORD>@postgres:5432/betting_odds
REDIS_URL=redis://:<REDIS_PASSWORD>@redis:6379/0
CELERY_BROKER_URL=redis://:<REDIS_PASSWORD>@redis:6379/1
CELERY_RESULT_BACKEND=redis://:<REDIS_PASSWORD>@redis:6379/2
```

---

### 2. Build images

```bash
docker compose build
```

This installs Python dependencies and Playwright's Chromium browser inside the image.
First build takes ~5 minutes. Subsequent builds use layer cache.

---

### 3. Start infrastructure services first

```bash
# Start only postgres and redis, wait for them to be healthy
docker compose up -d postgres redis

# Confirm both are healthy (status should show "healthy")
docker compose ps
```

---

### 4. Run database migrations

```bash
# Start the API container temporarily to run Alembic
docker compose run --rm api alembic upgrade head
```

Expected output:
```
INFO  [alembic.runtime.migration] Running upgrade  -> 001, Initial schema...
INFO  [alembic.runtime.migration] Done.
```

Verify the schema was created:
```bash
docker compose exec postgres psql -U odds_user -d betting_odds -c "\dt"
```

You should see: `bookmaker`, `sport`, `league`, `market_type`, `match`, `odds_snapshot`

---

### 5. Start all services

```bash
docker compose up -d
```

Check everything is running:
```bash
docker compose ps
```

All services should show `Up` or `healthy`:
- `postgres`
- `redis`
- `api`
- `celery_worker`
- `celery_beat`

---

### 6. Verify the API is live

```bash
curl http://localhost:8000/health
# Expected: {"status":"ok","service":"betting-odds-engine"}

curl http://localhost:8000/api/v1/odds/health
# Returns bookmaker scraper statuses
```

API docs (development mode only):
```
http://localhost:8000/docs
http://localhost:8000/redoc
```

---

### 7. Test the SSE live odds stream

Open a terminal and keep it running:

```bash
curl -N -H "Accept: text/event-stream" \
  http://localhost:8000/api/v1/odds/stream/test_match_id
```

Expected initial output:
```
event: connected
data: {"match_id": "test_match_id"}
```

Once scrapers are running, you'll see `event: odds_update` lines pushed automatically.

To stream a real match, substitute `test_match_id` with an `external_match_id` value
from the database:
```bash
docker compose exec postgres psql -U odds_user -d betting_odds \
  -c "SELECT external_match_id, home_team, away_team FROM match LIMIT 10;"
```

---

### 8. Test the arbitrage endpoint

```bash
curl "http://localhost:8000/api/v1/odds/arbitrage?sport=football&min_roi=0.5" | python3 -m json.tool
```

---

### 9. Monitor scraper workers

View live Celery logs:
```bash
docker compose logs -f celery_worker
```

View beat schedule logs:
```bash
docker compose logs -f celery_beat
```

Start Flower monitoring UI (optional):
```bash
docker compose --profile monitoring up -d flower
# Open: http://localhost:5555
# Login: admin / <REDIS_PASSWORD>
```

Prometheus metrics:
```bash
curl http://localhost:8000/metrics
```

---

### 10. Manually trigger a scrape

```bash
# Trigger a live odds scrape for Bet9ja right now
docker compose exec celery_worker celery -A workers.celery_app call \
  workers.tasks.scrape_live_odds --args='["bet9ja"]'

# Trigger for all bookmakers
docker compose exec celery_worker celery -A workers.celery_app call \
  workers.tasks.scrape_prematch_odds --args='[null]'
```

---

## API Reference

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/health` | Service health check |
| `GET` | `/api/v1/odds/health` | Per-bookmaker scraper status |
| `GET` | `/api/v1/odds/arbitrage` | Active arbitrage opportunities |
| `GET` | `/api/v1/odds/match/{match_id}` | Latest odds for a match |
| `GET` | `/api/v1/odds/stream/{match_id}` | SSE live odds stream |
| `GET` | `/metrics` | Prometheus metrics |

### HTTP Status Codes

| Code | Meaning |
|------|---------|
| `200` | Success |
| `400` | Bad request (suspended market, invalid math) |
| `404` | Match or resource not found |
| `422` | Pydantic validation failure |
| `429` | Rate limit exceeded (60 req/min default) |
| `503` | Bookmaker scraper is down |

---

## Bookmaker Endpoint Verification

All bookmaker API endpoints are marked with `# VERIFY:` comments in the scraper files.
Because these sites update their APIs regularly, you **must** verify endpoints before deploying.

### How to find the correct endpoint for any bookmaker:

1. Open the bookmaker's website in Chrome
2. Press `F12` → **Network** tab → Filter: **Fetch/XHR**
3. Reload the page and navigate to Football → Pre-match
4. Sort results by **Size** (largest responses are the odds payloads)
5. Click the request → **Preview** tab to confirm it's JSON odds data
6. Right-click → **Copy** → **Copy as cURL** to get the exact URL + headers
7. For WebSocket endpoints: Network tab → **WS** filter → click the connection → **Messages** tab

Files to update after verification:
- `scrapers/bet9ja_scraper.py` — `BET9JA_PREMATCH_URL`, `BET9JA_LIVE_URL`
- `scrapers/sportybet_scraper.py` — `SPORTYBET_PREMATCH_URL`, `SPORTYBET_LIVE_URL`, `SPORTYBET_WS_URL`
- `scrapers/websocket_handler.py` — `ONEWIN_WS_URL`, subscription message format

---

## Adding a New Bookmaker

1. Create `scrapers/<bookmaker>_scraper.py` following the pattern in `bet9ja_scraper.py`
2. Implement `_fetch_with_playwright()` and/or `_fetch_with_curl_cffi()`
3. Register it in `workers/tasks.py` → `SCRAPER_REGISTRY`
4. Add beat schedule entries in `workers/celery_app.py` → `beat_schedule`
5. Insert bookmaker row in the DB migration or manually:
   ```sql
   INSERT INTO bookmaker (slug, display_name, base_url, scraper_engine)
   VALUES ('mybookie', 'MyBookie', 'https://mybookie.ng', 'curl_cffi');
   ```

---

## Adding Future Monthly Partitions

The `odds_snapshot` table is range-partitioned by month. Add partitions ahead of time:

```sql
-- Run inside postgres container
docker compose exec postgres psql -U odds_user -d betting_odds

CREATE TABLE odds_snapshot_2027_01
PARTITION OF odds_snapshot
FOR VALUES FROM ('2027-01-01') TO ('2027-02-01');

CREATE TABLE odds_snapshot_2027_02
PARTITION OF odds_snapshot
FOR VALUES FROM ('2027-02-01') TO ('2027-03-01');
-- etc.
```

---

## Troubleshooting

### Playwright fails with "Executable not found"
```bash
docker compose exec celery_worker python -m playwright install chromium --with-deps
```

### Cloudflare blocking scrapes (persistent 403)
- Check `# VERIFY:` comments in scraper files for updated URL patterns
- Try rotating the `impersonate` target in curl_cffi (`chrome116`, `safari15_5`, `chrome120`)
- Add a residential proxy in `.env` → `HTTP_PROXY`
- Ensure `TWOCAPTCHA_API_KEY` is set for Turnstile/hCaptcha challenges

### Redis auth errors
Ensure passwords match exactly between `.env` and the `REDIS_URL` / `CELERY_BROKER_URL` values.

### Alembic "target database is not up to date"
```bash
docker compose run --rm api alembic stamp head
docker compose run --rm api alembic upgrade head
```

### Out of memory on celery_worker
Reduce `worker_concurrency` in `workers/celery_app.py` from 500 to 100–200 and
increase the Docker memory limit in `docker-compose.yml` if running Playwright.

---

## Project Structure

```
betting-odds-engine/
├── alembic/
│   ├── env.py                          # Async Alembic runner
│   └── versions/
│       └── 001_initial_partitioned_odds.py  # Schema + partitions
├── api/
│   ├── main.py                         # FastAPI app, middleware, lifespan
│   ├── dependencies.py                 # Redis, DB, rate-limit deps
│   └── routers/
│       └── odds.py                     # All odds endpoints + SSE
├── core/
│   ├── config.py                       # Pydantic BaseSettings
│   ├── logger.py                       # Loguru JSON setup + trace_id
│   ├── math_engine.py                  # Odds math (decimal module)
│   └── metrics.py                      # Prometheus metric definitions
├── db/
│   ├── base.py                         # SQLAlchemy DeclarativeBase
│   ├── models.py                       # ORM models (SQLAlchemy 2.0)
│   └── session.py                      # Async session factory
├── scrapers/
│   ├── base_scraper.py                 # Abstract dual-engine base
│   ├── bet9ja_scraper.py               # Playwright + curl_cffi
│   ├── sportybet_scraper.py            # curl_cffi + WebSocket
│   └── websocket_handler.py            # Generic WS→Redis bridge + 1win
├── workers/
│   ├── celery_app.py                   # Celery config, queues, beat
│   └── tasks.py                        # Scrape, arb scan, health tasks
├── docker-compose.yml                  # Full stack with resource limits
├── Dockerfile
├── alembic.ini
├── requirements.txt
└── .env.example
```
