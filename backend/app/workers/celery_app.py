"""Central Celery application configured with Redis broker and PostgreSQL durability."""

from __future__ import annotations

import logging
from typing import Any

from celery import Celery, signals

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging

logger = logging.getLogger(__name__)


def create_celery_app(settings: Settings | None = None) -> Celery:
    """Build and configure the OpsPilot Celery application instance."""
    resolved = settings or get_settings()

    app = Celery(
        "opspilot",
        broker=resolved.resolved_celery_broker_url,
        backend=None,
        include=["app.workers.ingestion_tasks"],
    )

    app.conf.update(
        # PostgreSQL ingestion_jobs is authoritative; avoid duplicating state in Redis backend.
        result_backend=None,
        task_ignore_result=True,
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        timezone="UTC",
        enable_utc=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        worker_concurrency=resolved.celery_worker_concurrency,
        task_soft_time_limit=resolved.celery_task_soft_time_limit_seconds,
        task_time_limit=resolved.celery_task_time_limit_seconds,
        task_always_eager=resolved.celery_task_always_eager,
        task_eager_propagates=resolved.celery_task_always_eager,
        broker_connection_retry_on_startup=True,
        broker_transport_options={
            "visibility_timeout": max(resolved.celery_task_time_limit_seconds + 120, 900),
            "socket_connect_timeout": 5,
            "socket_timeout": 5,
        },
        task_default_queue="ingestion",
    )
    return app


@signals.worker_init.connect
def _configure_worker_logging(**_: Any) -> None:
    """Ensure Celery worker processes inherit OpsPilot structured & redacted logging."""
    settings = get_settings()
    configure_logging(settings.log_level)
    logger.info("Initialized Celery worker logging level=%s", settings.log_level)


@signals.worker_shutting_down.connect
def _on_worker_shutting_down(sig: str = "", how: str = "", exitcode: int = 0, **_: Any) -> None:
    """Log graceful worker shutdown transitions."""
    logger.info("Celery worker shutting down signal=%s how=%s exitcode=%s", sig, how, exitcode)


celery_app = create_celery_app()
