# api/dependencies.py
from __future__ import annotations

from collections.abc import AsyncGenerator

import redis.asyncio as aioredis
from fastapi import Depends, HTTPException, Request, status
from loguru import logger

from core.config import get_settings

settings = get_settings()

# ---------------------------------------------------------------------------
# Redis client — single shared pool per process
# ---------------------------------------------------------------------------

_redis_pool: aioredis.Redis | None = None


async def get_redis() -> AsyncGenerator[aioredis.Redis, None]:
    global _redis_pool
    if _redis_pool is None:
        _redis_pool = aioredis.from_url(
            settings.redis_url,
            decode_responses=True,
            max_connections=50,
        )
    yield _redis_pool


# ---------------------------------------------------------------------------
# DB session
# ---------------------------------------------------------------------------

from db.session import get_db_session  # re-export for convenience
from sqlalchemy.ext.asyncio import AsyncSession


async def get_db(session: AsyncSession = Depends(get_db_session)) -> AsyncGenerator[AsyncSession, None]:
    yield session


# ---------------------------------------------------------------------------
# Rate limiting (simple Redis token bucket)
# ---------------------------------------------------------------------------

async def rate_limit(
    request: Request,
    redis: aioredis.Redis = Depends(get_redis),
) -> None:
    client_ip = request.client.host if request.client else "unknown"
    key = f"rate_limit:{client_ip}"
    limit = settings.rate_limit_per_minute

    try:
        pipe = redis.pipeline()
        pipe.incr(key)
        pipe.expire(key, 60)
        results = await pipe.execute()
        count = results[0]

        if count > limit:
            logger.warning("Rate limit exceeded", ip=client_ip, count=count, limit=limit)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded: {limit} requests/minute",
                headers={"Retry-After": "60"},
            )
    except HTTPException:
        raise
    except Exception as exc:
        # Don't block requests if Redis is down
        logger.error("Rate limit check failed", error=str(exc))
