# core/logger.py
from __future__ import annotations

import json
import sys
import uuid
from contextvars import ContextVar
from typing import Any

from loguru import logger

from core.config import get_settings

# Context variable for trace ID propagation across async tasks
_trace_id_var: ContextVar[str] = ContextVar("trace_id", default="")


def get_trace_id() -> str:
    tid = _trace_id_var.get()
    return tid if tid else str(uuid.uuid4())


def set_trace_id(trace_id: str) -> None:
    _trace_id_var.set(trace_id)


def generate_trace_id() -> str:
    tid = str(uuid.uuid4())
    _trace_id_var.set(tid)
    return tid


def _json_sink(message: Any) -> None:
    """Custom Loguru sink that emits structured JSON lines."""
    record = message.record
    trace_id = _trace_id_var.get("") or record["extra"].get("trace_id", "")

    log_entry = {
        "timestamp": record["time"].isoformat(),
        "level": record["level"].name,
        "message": record["message"],
        "module": record["module"],
        "function": record["function"],
        "line": record["line"],
        "trace_id": trace_id,
        "process": record["process"].id,
        "thread": record["thread"].id,
    }

    # Merge any extra fields the caller passed
    extra = {k: v for k, v in record["extra"].items() if k != "trace_id"}
    if extra:
        log_entry["extra"] = extra

    # Include exception info if present
    if record["exception"] is not None:
        exc = record["exception"]
        log_entry["exception"] = {
            "type": exc.type.__name__ if exc.type else None,
            "value": str(exc.value) if exc.value else None,
        }

    sys.stdout.write(json.dumps(log_entry, default=str) + "\n")
    sys.stdout.flush()


def setup_logging() -> None:
    """Configure Loguru for structured JSON output. Call once at startup."""
    settings = get_settings()

    # Remove Loguru's default handler
    logger.remove()

    if settings.app_env == "development":
        # Human-readable format in dev
        logger.add(
            sys.stderr,
            level=settings.log_level,
            format=(
                "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
                "<level>{level: <8}</level> | "
                "<cyan>{module}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
                "<level>{message}</level>"
            ),
            colorize=True,
            backtrace=True,
            diagnose=True,
        )
    else:
        # Structured JSON in staging/prod
        logger.add(
            _json_sink,
            level=settings.log_level,
            serialize=False,  # we handle serialization ourselves
            backtrace=False,
            diagnose=False,
            enqueue=True,  # thread-safe async logging
        )

    logger.info(
        "Logging initialised",
        env=settings.app_env,
        level=settings.log_level,
    )
