from __future__ import annotations

from .celery_app import celery_app
from .import_processor import process_intake_record


@celery_app.task(name="mavuno_import_api.process_intake_record", bind=True, autoretry_for=(), max_retries=None)
def process_intake_record_task(self, intake_id: int) -> dict:
    result = process_intake_record(intake_id).as_dict()
    if result["status"] == "retrying":
        raise self.retry(
            countdown=result.get("retry_after_seconds") or 30,
            exc=RuntimeError(result.get("error") or "Retryable import failure."),
        )
    return result
