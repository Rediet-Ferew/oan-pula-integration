from __future__ import annotations

from .config import get_settings


settings = get_settings()
GEN2 = settings.import_write_target == "gen2_intake"

try:
    from celery import Celery
except ImportError as exc:  # pragma: no cover - import-time deployment guard
    raise RuntimeError("Celery is not installed. Install project dependencies first.") from exc


celery_app = Celery(
    "mavuno_import_api",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["mavuno_import_api.tasks", *(["mavuno_import_api.gen2.tasks"] if GEN2 else [])],
)

celery_app.conf.update(
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_default_queue="mavuno_import",
)

if GEN2:
    from .gen2.config import get_settings as get_gen2_settings

    gen2_settings = get_gen2_settings()
    beat_schedule = {
        "gen2-dispatch-due": {
            "task": "mavuno_import_api.gen2.dispatch_due",
            "schedule": gen2_settings.dispatch_interval_seconds,
        },
    }
    if gen2_settings.approver_enabled:
        beat_schedule["gen2-review-approvals"] = {
            "task": "mavuno_import_api.gen2.review_approvals",
            "schedule": gen2_settings.dispatch_interval_seconds,
        }
    celery_app.conf.update(
        beat_schedule=beat_schedule,
        # The API must not stall when Redis is down: the row is safe and beat sends it.
        task_publish_retry=False,
        broker_connection_timeout=2,
        broker_transport_options={"socket_connect_timeout": 2},
    )
