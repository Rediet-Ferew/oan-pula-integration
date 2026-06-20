from __future__ import annotations

from .celery_app import celery_app
from .import_processor import process_intake_record


@celery_app.task(name="mavuno_import_api.process_intake_record", autoretry_for=(), max_retries=0)
def process_intake_record_task(intake_id: int) -> dict:
    return process_intake_record(intake_id).as_dict()
