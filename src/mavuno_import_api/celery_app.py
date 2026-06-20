from __future__ import annotations

from .config import get_settings


settings = get_settings()

try:
    from celery import Celery
except ImportError as exc:  # pragma: no cover - import-time deployment guard
    raise RuntimeError("Celery is not installed. Install project dependencies first.") from exc


celery_app = Celery(
    "mavuno_import_api",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["mavuno_import_api.tasks"],
)

celery_app.conf.update(
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_default_queue="mavuno_import",
)
