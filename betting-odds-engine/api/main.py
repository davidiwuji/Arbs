# api/main.py
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from collections.abc import AsyncGenerator

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from loguru import logger
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST

from core.config import get_settings
from core.logger import setup_logging, generate_trace_id, set_trace_id
from core.metrics import api_requests_total
from api.routers import odds

settings = get_settings()


# ---------------------------------------------------------------------------
# Lifespan (startup / shutdown)
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    setup_logging()
    logger.info(
        "Betting Odds Engine starting",
        env=settings.app_env,
        version="1.0.0",
    )

    # Validate DB connection on startup
    try:
        from db.session import engine
        async with engine.connect() as conn:
            await conn.execute(__import__("sqlalchemy").text("SELECT 1"))
        logger.info("PostgreSQL connection OK")
    except Exception as exc:
        logger.error("PostgreSQL connection failed at startup", error=str(exc))

    # Validate Redis connection on startup
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(settings.redis_url, decode_responses=True)
        await r.ping()
        await r.aclose()
        logger.info("Redis connection OK")
    except Exception as exc:
        logger.error("Redis connection failed at startup", error=str(exc))

    yield

    logger.info("Betting Odds Engine shutting down")
    from db.session import engine
    await engine.dispose()


# ---------------------------------------------------------------------------
# App instance
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Betting Odds Engine",
    description=(
        "Real-time and historical sports betting odds aggregation API "
        "for Nigerian bookmakers: Bet9ja, SportyBet, BetKing, 1xBet, NairaBet, 1win."
    ),
    version="1.0.0",
    docs_url="/docs" if not settings.is_production else None,
    redoc_url="/redoc" if not settings.is_production else None,
    lifespan=lifespan,
)

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if not settings.is_production else [],
    allow_credentials=True,
    allow_methods=["GET"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Middleware: trace ID + request logging + metrics
# ---------------------------------------------------------------------------

@app.middleware("http")
async def request_middleware(request: Request, call_next):  # type: ignore
    trace_id = request.headers.get("X-Trace-ID") or generate_trace_id()
    set_trace_id(trace_id)

    start = time.perf_counter()
    try:
        response: Response = await call_next(request)
    except Exception as exc:
        logger.error(
            "Unhandled exception in request",
            path=request.url.path,
            error=str(exc),
            trace_id=trace_id,
        )
        response = JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error"},
        )

    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
    response.headers["X-Trace-ID"] = trace_id
    response.headers["X-Response-Time-Ms"] = str(elapsed_ms)

    logger.info(
        "HTTP request",
        method=request.method,
        path=request.url.path,
        status=response.status_code,
        duration_ms=elapsed_ms,
        trace_id=trace_id,
    )

    api_requests_total.labels(
        method=request.method,
        endpoint=request.url.path,
        status_code=response.status_code,
    ).inc()

    return response

# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

app.include_router(odds.router)

# ---------------------------------------------------------------------------
# Health & metrics endpoints
# ---------------------------------------------------------------------------

@app.get("/health", tags=["system"], status_code=status.HTTP_200_OK)
async def health_check() -> dict:
    return {"status": "ok", "service": "betting-odds-engine"}


@app.get("/metrics", tags=["system"], include_in_schema=False)
async def prometheus_metrics() -> Response:
    if not settings.prometheus_enabled:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    return Response(
        content=generate_latest(),
        media_type=CONTENT_TYPE_LATEST,
    )


# ---------------------------------------------------------------------------
# Exception handlers
# ---------------------------------------------------------------------------

@app.exception_handler(404)
async def not_found_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": "Resource not found"},
    )


@app.exception_handler(500)
async def server_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error("500 error", path=request.url.path, error=str(exc))
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal server error"},
    )
