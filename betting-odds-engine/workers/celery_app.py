# workers/celery_app.py
from __future__ import annotations

from celery import Celery
from kombu import Exchange, Queue
from core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "betting_odds",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["workers.tasks"],
)

celery_app.conf.update(
    task_serializer="json", result_serializer="json", accept_content=["json"],
    timezone="Africa/Lagos", enable_utc=True,
    worker_pool="gevent", worker_concurrency=500,
    result_expires=3600,
    task_acks_late=True, task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_default_rate_limit="30/m",
    task_max_retries=settings.scraper_retry_max,
)

live_exchange    = Exchange("live_odds",    type="direct")
prematch_exchange = Exchange("prematch_odds", type="direct")
default_exchange  = Exchange("default",      type="direct")

celery_app.conf.task_queues = (
    Queue("live_odds",    exchange=live_exchange,    routing_key="live_odds",    queue_arguments={"x-max-priority": 10}),
    Queue("prematch_odds",exchange=prematch_exchange,routing_key="prematch_odds",queue_arguments={"x-max-priority": 6}),
    Queue("default",      exchange=default_exchange, routing_key="default"),
)
celery_app.conf.task_default_queue       = "default"
celery_app.conf.task_default_exchange    = "default"
celery_app.conf.task_default_routing_key = "default"

celery_app.conf.task_routes = {
    "workers.tasks.scrape_live_odds":      {"queue":"live_odds",    "routing_key":"live_odds",    "priority":9},
    "workers.tasks.scrape_prematch_odds":  {"queue":"prematch_odds","routing_key":"prematch_odds","priority":5},
    "workers.tasks.run_arbitrage_scan":    {"queue":"prematch_odds","routing_key":"prematch_odds","priority":7},
    "workers.tasks.update_bookmaker_health":{"queue":"default","priority":3},
}

_10M = 600.0

ALL_BOOKMAKERS = [
    "bet9ja","sportybet","betking","accessbet","1xbet","merrybet",
    "betpawa","bangbet","betway","nairabet","22bet","melbet",
    "surebet247","betbonanza","paripesa","mozzartbet","livescorebet","hollywoodbets",
]

celery_app.conf.beat_schedule = {
    # --- Pre-match: every 10 minutes per bookmaker ---
    **{f"scrape-{slug}": {
        "task": "workers.tasks.scrape_prematch_odds",
        "schedule": _10M,
        "args": (slug,),
    } for slug in ALL_BOOKMAKERS},

    # --- Live odds: every 30 seconds (all bookmakers in one task) ---
    "scrape-live-all": {
        "task": "workers.tasks.scrape_live_odds",
        "schedule": 30.0,
        "args": (None,),
    },

    # --- Arbitrage scan: every 60 seconds ---
    "run-arbitrage-scan": {
        "task": "workers.tasks.run_arbitrage_scan",
        "schedule": 60.0,
    },

    # --- Health check: every 3 minutes ---
    "bookmaker-health-check": {
        "task": "workers.tasks.update_bookmaker_health",
        "schedule": 180.0,
    },
}
