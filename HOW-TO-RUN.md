# HOW TO RUN — ArbScan + Betting Odds Engine

This guide covers three scenarios:
1. **Local (full Docker stack)** — API + Celery + DB + Redis + Frontend all on your machine
2. **Local (bare metal / no Docker)** — faster iteration during development
3. **Production (Vercel frontend + Railway/Render API)**

---

## Project Layout

```
/
├── betting-odds-engine/    ← FastAPI + Celery backend
└── arbs-app/               ← React/Vite frontend
```

---

## SCENARIO 1 — Local with Docker (recommended first run)

This spins up everything: PostgreSQL, Redis, FastAPI, Celery worker, Celery beat, and the Vite dev server.

### Step 1 — Configure the API

```bash
cd betting-odds-engine
cp .env.example .env
```

Edit `.env` — set these five values (everything else has sensible defaults):

```env
SECRET_KEY=<run: python -c "import secrets; print(secrets.token_hex(32))">
POSTGRES_PASSWORD=mypassword123
REDIS_PASSWORD=myredispass123
DATABASE_URL=postgresql+asyncpg://odds_user:mypassword123@postgres:5432/betting_odds
REDIS_URL=redis://:myredispass123@redis:6379/0
CELERY_BROKER_URL=redis://:myredispass123@redis:6379/1
CELERY_RESULT_BACKEND=redis://:myredispass123@redis:6379/2
```

### Step 2 — Build and start infrastructure

```bash
# Build images (first time ~5 mins)
docker compose build

# Start postgres + redis first
docker compose up -d postgres redis

# Wait ~10 seconds, then confirm both are healthy
docker compose ps
# Both should show: "healthy"
```

### Step 3 — Run database migrations

```bash
docker compose run --rm api alembic upgrade head
```

Expected output:
```
INFO  [alembic.runtime.migration] Running upgrade -> 001, Initial schema...
INFO  [alembic.runtime.migration] Done.
```

### Step 4 — Start all services

```bash
docker compose up -d
docker compose ps
```

All five services should be `Up`:
- `postgres` — database
- `redis` — broker + pub/sub
- `api` — FastAPI on :8000
- `celery_worker` — scraper workers
- `celery_beat` — 10-minute scrape scheduler

### Step 5 — Verify the API

```bash
# Health check
curl http://localhost:8000/health
# → {"status":"ok","service":"betting-odds-engine"}

# Bookmakers list
curl http://localhost:8000/api/v1/odds/bookmakers | python3 -m json.tool

# Arbitrage endpoint
curl "http://localhost:8000/api/v1/odds/arbitrage?sport=football&min_roi=0.5" | python3 -m json.tool

# SSE stream (keep running — events arrive as scrapers push odds)
curl -N -H "Accept: text/event-stream" http://localhost:8000/api/v1/odds/stream/test_match_id
```

### Step 6 — Configure and start the frontend

```bash
cd ../arbs-app
cp .env.example .env
# Leave VITE_API_URL empty — the Vite proxy handles /api → localhost:8000

npm install
npm run dev
```

Open: **http://localhost:3000**

The Vite proxy in `vite.config.js` forwards all `/api/*` requests to `http://localhost:8000`,
so there are no CORS issues in development.

### Step 7 — Manually trigger a scrape (don't wait 10 minutes)

```bash
# Trigger all bookmakers immediately
docker compose exec celery_worker celery -A workers.celery_app call \
  workers.tasks.scrape_prematch_odds --args='[null]'

# Trigger arbitrage scan immediately
docker compose exec celery_worker celery -A workers.celery_app call \
  workers.tasks.run_arbitrage_scan
```

### Useful Docker commands

```bash
# View API logs live
docker compose logs -f api

# View scraper worker logs
docker compose logs -f celery_worker

# View beat scheduler logs (confirms 10-min interval is firing)
docker compose logs -f celery_beat

# Stop everything
docker compose down

# Stop and wipe all data (fresh start)
docker compose down -v
```

---

## SCENARIO 2 — Local bare metal (no Docker, faster dev loop)

Use this when you want to iterate quickly without rebuilding Docker images.

### Prerequisites

- Python 3.11+
- PostgreSQL 15+ running locally
- Redis 7+ running locally
- Node.js 18+

### Step 1 — PostgreSQL setup

```bash
# macOS
brew install postgresql@16 && brew services start postgresql@16

# Ubuntu
sudo apt install postgresql-16 && sudo systemctl start postgresql

# Create DB and user
psql postgres -c "CREATE USER odds_user WITH PASSWORD 'localpass';"
psql postgres -c "CREATE DATABASE betting_odds OWNER odds_user;"
```

### Step 2 — Redis setup

```bash
# macOS
brew install redis && brew services start redis

# Ubuntu
sudo apt install redis-server && sudo systemctl start redis
```

### Step 3 — Python environment

```bash
cd betting-odds-engine

python3.11 -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate

pip install -r requirements.txt

# Install Playwright browsers
playwright install chromium --with-deps
```

### Step 4 — Environment config

```bash
cp .env.example .env
```

Update `.env` for local bare-metal (use 127.0.0.1, not container names):

```env
SECRET_KEY=<python -c "import secrets; print(secrets.token_hex(32))">
POSTGRES_HOST=127.0.0.1
POSTGRES_PASSWORD=localpass
REDIS_HOST=127.0.0.1
REDIS_PASSWORD=
DATABASE_URL=postgresql+asyncpg://odds_user:localpass@127.0.0.1:5432/betting_odds
REDIS_URL=redis://127.0.0.1:6379/0
CELERY_BROKER_URL=redis://127.0.0.1:6379/1
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/2
PLAYWRIGHT_HEADLESS=true
APP_ENV=development
```

### Step 5 — Run migrations

```bash
alembic upgrade head
```

### Step 6 — Start three terminal processes

**Terminal 1 — FastAPI**
```bash
cd betting-odds-engine
source .venv/bin/activate
uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload
```

**Terminal 2 — Celery worker**
```bash
cd betting-odds-engine
source .venv/bin/activate
celery -A workers.celery_app worker \
  --pool=gevent \
  --concurrency=100 \
  --queues=live_odds,prematch_odds,default \
  --loglevel=info
```

**Terminal 3 — Celery beat (scheduler)**
```bash
cd betting-odds-engine
source .venv/bin/activate
celery -A workers.celery_app beat \
  --loglevel=info \
  --schedule /tmp/celerybeat-schedule
```

### Step 7 — Start the frontend

```bash
cd arbs-app
cp .env.example .env     # leave VITE_API_URL empty
npm install
npm run dev
```

Open **http://localhost:3000**

---

## SCENARIO 3 — Vercel (frontend) + Railway (API)

Vercel hosts the static React build. The API needs a persistent server (Railway, Render, or a VPS)
because it runs Celery workers — Vercel's serverless functions don't support long-running processes.

### Part A — Deploy the API to Railway

1. Create account at [railway.app](https://railway.app)

2. In the Railway dashboard: **New Project → Deploy from GitHub repo**
   - Select your `betting-odds-engine` repo

3. Add services:
   - **PostgreSQL** plugin (Railway managed)
   - **Redis** plugin (Railway managed)

4. Set environment variables in Railway (Settings → Variables):
   ```
   APP_ENV=production
   SECRET_KEY=<generate>
   DATABASE_URL=<Railway provides this automatically as $DATABASE_URL>
   REDIS_URL=<Railway provides this automatically as $REDIS_URL>
   CELERY_BROKER_URL=<same as REDIS_URL with /1>
   CELERY_RESULT_BACKEND=<same as REDIS_URL with /2>
   PLAYWRIGHT_HEADLESS=true
   TWOCAPTCHA_API_KEY=<your key>
   ```

5. Railway auto-detects the `Dockerfile` and builds it.
   The default start command runs the API. You also need the Celery worker:
   - Add a second Railway service pointing to the same repo
   - Override the start command:
     ```
     celery -A workers.celery_app worker --pool=gevent --concurrency=200 --queues=live_odds,prematch_odds,default --loglevel=info
     ```
   - Add a third service for beat:
     ```
     celery -A workers.celery_app beat --loglevel=info --schedule /tmp/celerybeat-schedule
     ```

6. Run migrations via Railway's shell tab:
   ```bash
   alembic upgrade head
   ```

7. Note your Railway API URL — it looks like: `https://betting-odds-engine-production.up.railway.app`

### Part B — Update API CORS for your Vercel domain

Before deploying the frontend, edit `betting-odds-engine/api/main.py`.
Find the CORS middleware section and update `allow_origins`:

```python
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://your-arbs-app.vercel.app",       # ← your Vercel URL
        "https://your-arbs-app-git-main-you.vercel.app",
        "http://localhost:3000",                   # keep for local dev
    ],
    allow_credentials=True,
    allow_methods=["GET"],
    allow_headers=["*"],
)
```

Commit and push — Railway will auto-redeploy.

### Part C — Deploy the frontend to Vercel

1. Push `arbs-app/` to GitHub (can be in the same monorepo or separate)

2. Go to [vercel.com](https://vercel.com) → **New Project → Import Git Repository**

3. Configure:
   - **Framework preset**: Vite
   - **Root directory**: `arbs-app` (if monorepo)
   - **Build command**: `npm run build`
   - **Output directory**: `dist`

4. Set environment variable:
   ```
   VITE_API_URL=https://betting-odds-engine-production.up.railway.app
   ```
   ⚠ This must have NO trailing slash.

5. Click **Deploy**.

6. Vercel gives you a URL like `https://arbs-app.vercel.app` — open it.

### Part D — Verify the full production stack

```bash
# API health
curl https://your-api.railway.app/health

# Bookmakers
curl https://your-api.railway.app/api/v1/odds/bookmakers

# Arb scan
curl "https://your-api.railway.app/api/v1/odds/arbitrage?sport=football&min_roi=0.5"

# SSE (from terminal — will stream live if scrapers are running)
curl -N -H "Accept: text/event-stream" \
  https://your-api.railway.app/api/v1/odds/stream/test_match_id
```

---

## Scrape interval summary

| Task | Interval | Queue |
|------|----------|-------|
| Pre-match odds (each bookmaker) | **10 minutes** | `prematch_odds` |
| Live/in-play odds | 30 seconds | `live_odds` |
| Arbitrage scan | 60 seconds | `prematch_odds` |
| Bookmaker health check | 3 minutes | `default` |

To change the pre-match interval, edit `workers/celery_app.py`:
```python
_10_MINUTES = 600.0  # ← change this value (seconds)
```

---

## Troubleshooting

### Frontend shows "API error: Failed to fetch"
- Confirm the API is running: `curl http://localhost:8000/health`
- Check `VITE_API_URL` in `arbs-app/.env`
- If using Docker, confirm the `api` container is healthy: `docker compose ps`

### Arb list is empty
- Scrapers need to have run at least once. Trigger manually:
  ```bash
  # Docker:
  docker compose exec celery_worker celery -A workers.celery_app call \
    workers.tasks.scrape_prematch_odds --args='[null]'
  ```
- Check bookmaker health at `/api/v1/odds/health`
- Check that `# VERIFY:` endpoint URLs in the scraper files are correct

### Celery worker not picking up tasks
- Confirm Redis is running: `redis-cli ping` → `PONG`
- Check broker URL matches in `.env`
- Docker: `docker compose logs celery_worker`

### Vercel build fails
- Ensure `arbs-app/package.json` exists and `npm run build` works locally first
- Check that `VITE_API_URL` environment variable is set in Vercel project settings

### Railway API crashes on startup
- Usually a missing env var — check Railway logs
- Most common: `DATABASE_URL` not set, or Alembic migrations not run
