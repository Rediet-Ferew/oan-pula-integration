from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
import logging

from .config import Settings, get_settings
from .database import ImageActionRecord, MavunoDatabase
from .image_payload import enrich_payload_images, remove_existing_land_certificate_images
from .image_storage import (
    cache_land_certificate_for_retry,
    cleanup_cached_image,
    land_certificate_uses_vm_storage,
    payload_with_cached_image,
)
from .odoo_direct_db import OdooDirectDatabase, _land_certificate_payload
from .payload_mapper import map_land_information, normalize_batch_record, normalize_payload
from .retry_policy import is_retryable_error, retry_delay_seconds
from .schemas import MavunoLandInformationUpdateRequest

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProcessRecordResult:
    intake_id: int
    record_id: str | None
    status: str
    stored_record_id: int | None = None
    partner_id: int | None = None
    partner_name: str | None = None
    skipped_record_id: int | None = None
    reason: str | None = None
    error: str | None = None
    retryable: bool = False
    retry_count: int = 0
    retry_after_seconds: int | None = None
    image_actions_queued: int = 0
    image_actions_processed: int = 0
    image_actions_pending: int = 0
    image_actions_skipped: int = 0
    image_actions_failed: int = 0
    image_action_errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def process_intake_record(intake_id: int, settings: Settings | None = None) -> ProcessRecordResult:
    settings = settings or get_settings()
    database = MavunoDatabase(settings)
    database.ensure_intake_schema()
    intake = database.get_intake_record(intake_id)
    if not intake:
        raise ValueError(f"Intake record not found: {intake_id}")

    database.update_intake_record(intake_id, status="processing")
    raw_record = intake.raw_record
    raw_payload = raw_record.get("payload") or intake.raw_payload or {}

    try:
        if intake.write_target == "odoo_direct_land_information":
            return _process_land_information_intake_record(
                database=database,
                intake=intake,
                raw_record=raw_record,
                settings=settings,
            )

        direct_database = OdooDirectDatabase(settings) if settings.import_write_target == "odoo_direct" else None
        if direct_database:
            existing_certificate_land_ids = direct_database.existing_land_certificate_land_ids(
                normalize_batch_record(raw_record)["payload"]
            )
            if existing_certificate_land_ids:
                raw_payload = remove_existing_land_certificate_images(raw_payload, existing_certificate_land_ids)
                raw_record["payload"] = raw_payload

        if settings.image_fetch_enabled:
            raw_payload = enrich_payload_images(
                raw_payload,
                timeout_seconds=settings.image_fetch_timeout_seconds,
                max_bytes=settings.image_fetch_max_bytes,
            )
            raw_record["payload"] = raw_payload

        normalized_record = normalize_batch_record(raw_record)
        mapped_payload = normalized_record["payload"]

        if settings.import_write_target == "odoo_direct":
            imported = direct_database.import_farmer(
                mapped_payload,
                allow_updates=settings.import_allow_updates,
            )
            if imported.skipped:
                skipped_record = database.insert_skipped_update(
                    batch_reference=intake.batch_reference,
                    import_xmlid=intake.import_xmlid,
                    record_id=intake.record_id,
                    write_target=settings.import_write_target,
                    matched_partner_id=imported.partner_id,
                    matched_partner_name=imported.partner_name,
                    raw_payload=raw_payload,
                    mapped_payload=mapped_payload,
                    reason=imported.reason or "Existing partner matched; updates are disabled.",
                )
                database.update_intake_record(
                    intake_id,
                    status="skipped",
                    enriched_payload=raw_payload,
                    mapped_payload=mapped_payload,
                    partner_id=imported.partner_id,
                    partner_name=imported.partner_name,
                    error=imported.reason,
                    clear_retry_state=True,
                )
                _cleanup_if_enabled(database, settings)
                return ProcessRecordResult(
                    intake_id=intake_id,
                    record_id=intake.record_id,
                    status="skipped",
                    partner_id=imported.partner_id,
                    partner_name=imported.partner_name,
                    skipped_record_id=skipped_record.id,
                    reason=imported.reason,
                )

            queued_actions = _queue_image_actions(
                database,
                settings=settings,
                batch_reference=intake.batch_reference,
                record_id=intake.record_id,
                intake_id=intake_id,
                partner_id=imported.partner_id,
                mapped_payload=mapped_payload,
            )
            for member_id, member_payload in imported.member_farmers:
                queued_actions.extend(_queue_image_actions(
                    database, settings=settings, batch_reference=intake.batch_reference,
                    record_id=intake.record_id, intake_id=intake_id,
                    partner_id=member_id, mapped_payload=member_payload,
                ))
            image_counts = _process_image_actions(
                queued_actions,
                database=database,
                direct_database=direct_database,
                settings=settings,
            )
            image_error_summary = _image_error_summary(image_counts["errors"])
            database.update_intake_record(
                intake_id,
                status="success",
                error=image_error_summary,
                enriched_payload=raw_payload,
                mapped_payload=mapped_payload,
                partner_id=imported.partner_id,
                partner_name=imported.partner_name,
                clear_retry_state=True,
            )
            _cleanup_if_enabled(database, settings)
            return ProcessRecordResult(
                intake_id=intake_id,
                record_id=intake.record_id,
                status="success",
                partner_id=imported.partner_id,
                partner_name=imported.partner_name,
                image_actions_queued=len(queued_actions),
                image_actions_processed=image_counts["processed"],
                image_actions_pending=image_counts["pending"],
                image_actions_skipped=image_counts["skipped"],
                image_actions_failed=image_counts["failed"],
                image_action_errors=image_counts["errors"],
            )

        if settings.import_write_target == "staging":
            stored = database.insert_record(
                batch_reference=intake.batch_reference,
                import_xmlid=intake.import_xmlid,
                record_id=intake.record_id,
                raw_payload=raw_payload,
                mapped_payload=mapped_payload,
            )
            database.update_intake_record(
                intake_id,
                status="success",
                enriched_payload=raw_payload,
                mapped_payload=mapped_payload,
                stored_record_id=stored.id,
                partner_name=stored.full_name,
                clear_retry_state=True,
            )
            _cleanup_if_enabled(database, settings)
            return ProcessRecordResult(
                intake_id=intake_id,
                record_id=intake.record_id,
                status="success",
                stored_record_id=stored.id,
                partner_name=stored.full_name,
            )

        raise ValueError("MAVUNO_IMPORT_WRITE_TARGET must be 'staging' or 'odoo_direct'.")
    except Exception as exc:
        retryable = settings.import_retry_enabled and is_retryable_error(exc)
        if retryable and intake.retry_count < settings.import_max_retries:
            next_retry_count = intake.retry_count + 1
            delay_seconds = retry_delay_seconds(
                retry_count=next_retry_count,
                base_seconds=settings.import_retry_backoff_seconds,
                max_seconds=settings.import_retry_backoff_max_seconds,
            )
            database.update_intake_record(
                intake_id,
                status="retrying",
                error=str(exc),
                retryable=True,
                increment_retry_count=True,
                next_retry_at=datetime.now(timezone.utc) + timedelta(seconds=delay_seconds),
            )
            return ProcessRecordResult(
                intake_id=intake_id,
                record_id=intake.record_id,
                status="retrying",
                error=str(exc),
                retryable=True,
                retry_count=next_retry_count,
                retry_after_seconds=delay_seconds,
            )

        database.update_intake_record(
            intake_id,
            status="failed",
            error=str(exc),
            retryable=retryable,
            next_retry_at=None,
        )
        _cleanup_if_enabled(database, settings)
        return ProcessRecordResult(
            intake_id=intake_id,
            record_id=intake.record_id,
            status="failed",
            error=str(exc),
            retryable=retryable,
            retry_count=intake.retry_count,
        )


def _process_land_information_intake_record(
    *,
    database: MavunoDatabase,
    intake,
    raw_record: dict[str, Any],
    settings: Settings,
) -> ProcessRecordResult:
    if settings.import_write_target != "odoo_direct":
        raise ValueError("Land information updates require MAVUNO_IMPORT_WRITE_TARGET='odoo_direct'.")

    direct_database = OdooDirectDatabase(settings)
    request = MavunoLandInformationUpdateRequest.model_validate(raw_record)
    raw_land_payload = {
        "farmer": {
            "production": {
                "land_information": request.land_information,
            }
        }
    }
    if settings.image_fetch_enabled:
        raw_land_payload = enrich_payload_images(
            raw_land_payload,
            timeout_seconds=settings.image_fetch_timeout_seconds,
            max_bytes=settings.image_fetch_max_bytes,
        )
    land_information = (
        (raw_land_payload.get("farmer") or {})
        .get("production", {})
        .get("land_information")
        or []
    )
    mapped_land_information = map_land_information(land_information)
    national_id_fields = normalize_payload({"farmer": {"national_id": request.national_id.model_dump()}})

    result = direct_database.update_land_information(
        farm_id=request.farm_id,
        national_id_fields=national_id_fields,
        land_information_ids=mapped_land_information,
    )

    mapped_payload = {
        "mavuno_source_metadata": {"farm_id": request.farm_id},
        "land_information_ids": mapped_land_information,
    }
    if result.status == "skipped":
        skipped_record = database.insert_skipped_update(
            batch_reference=intake.batch_reference,
            import_xmlid=intake.import_xmlid,
            record_id=intake.record_id,
            write_target=intake.write_target or "odoo_direct_land_information",
            matched_partner_id=result.partner_id,
            matched_partner_name=result.partner_name,
            raw_payload=raw_record,
            mapped_payload=mapped_payload,
            reason=result.reason or "Land information update skipped.",
        )
        database.update_intake_record(
            intake.id,
            status="skipped",
            enriched_payload=raw_land_payload,
            mapped_payload=mapped_payload,
            partner_id=result.partner_id,
            partner_name=result.partner_name,
            error=result.reason,
            clear_retry_state=True,
        )
        _cleanup_if_enabled(database, settings)
        return ProcessRecordResult(
            intake_id=intake.id,
            record_id=intake.record_id,
            status="skipped",
            partner_id=result.partner_id,
            partner_name=result.partner_name,
            skipped_record_id=skipped_record.id,
            reason=result.reason,
        )

    if result.status == "failed":
        database.update_intake_record(
            intake.id,
            status="failed",
            enriched_payload=raw_land_payload,
            mapped_payload=mapped_payload,
            error=result.reason,
            clear_retry_state=True,
        )
        _cleanup_if_enabled(database, settings)
        return ProcessRecordResult(
            intake_id=intake.id,
            record_id=intake.record_id,
            status="failed",
            error=result.reason,
        )

    queued_actions = _queue_image_actions(
        database,
        settings=settings,
        batch_reference=intake.batch_reference,
        record_id=intake.record_id,
        intake_id=intake.id,
        partner_id=result.partner_id,
        mapped_payload=mapped_payload,
    )
    image_counts = _process_image_actions(
        queued_actions,
        database=database,
        direct_database=direct_database,
        settings=settings,
    )
    image_error_summary = _image_error_summary(image_counts["errors"])
    database.update_intake_record(
        intake.id,
        status="success",
        error=image_error_summary,
        enriched_payload=raw_land_payload,
        mapped_payload=mapped_payload,
        partner_id=result.partner_id,
        partner_name=result.partner_name,
        clear_retry_state=True,
    )
    _cleanup_if_enabled(database, settings)
    return ProcessRecordResult(
        intake_id=intake.id,
        record_id=intake.record_id,
        status="success",
        partner_id=result.partner_id,
        partner_name=result.partner_name,
        image_actions_queued=len(queued_actions),
        image_actions_processed=image_counts["processed"],
        image_actions_pending=image_counts["pending"],
        image_actions_skipped=image_counts["skipped"],
        image_actions_failed=image_counts["failed"],
        image_action_errors=image_counts["errors"],
    )


def _cleanup_if_enabled(database: MavunoDatabase, settings: Settings) -> None:
    if not settings.cleanup_enabled:
        return
    try:
        counts = database.cleanup_processed_payloads(
            retention_days=settings.cleanup_retention_days,
            limit=settings.cleanup_limit,
        )
        logger.info("Mavuno import cleanup completed: %s", counts)
    except Exception:
        logger.warning("Mavuno import cleanup failed.", exc_info=True)


def _image_has_content(image: dict[str, Any]) -> bool:
    return bool(image.get("data_base64") or image.get("content"))


def _queue_image_actions(
    database: MavunoDatabase,
    *,
    settings: Settings,
    batch_reference: str | None,
    record_id: str | None,
    intake_id: int | None,
    partner_id: int | None,
    mapped_payload: dict[str, Any],
) -> list[ImageActionRecord]:
    actions = []
    farmer_id = _farmer_id_for_cache(mapped_payload, record_id)

    for item in mapped_payload.get("land_information_ids") or []:
        certificate = _land_certificate_payload(item)
        if not certificate:
            continue
        land_id = item.get("land_id") or item.get("hh_member_land_id")
        certificate = cache_land_certificate_for_retry(
            settings,
            farmer_id=farmer_id,
            land_id=land_id,
            certificate=certificate,
        )
        actions.append(
            database.insert_image_action(
                batch_reference=batch_reference,
                record_id=record_id,
                intake_id=intake_id,
                partner_id=partner_id,
                target_model="g2p_land_information",
                target_key=land_id,
                image_label="land_certificate",
                image_payload=certificate,
            )
        )

    for image in mapped_payload.get("survey_images") or []:
        if not isinstance(image, dict) or not _image_has_content(image):
            continue
        label = image.get("label") or "survey_image"
        actions.append(
            database.insert_image_action(
                batch_reference=batch_reference,
                record_id=record_id,
                intake_id=intake_id,
                partner_id=partner_id,
                target_model="res_partner",
                target_key=label,
                image_label=label,
                image_payload=image,
            )
        )

    return actions


def _process_image_actions(
    actions: list[ImageActionRecord],
    *,
    database: MavunoDatabase,
    direct_database: OdooDirectDatabase,
    settings: Settings,
) -> dict[str, Any]:
    counts: dict[str, Any] = {"processed": 0, "pending": 0, "skipped": 0, "failed": 0, "errors": []}

    for action in actions:
        try:
            if action.target_model == "g2p_land_information" and action.image_label == "land_certificate":
                if action.partner_id is None:
                    raise ValueError("Image action is missing partner_id.")
                if land_certificate_uses_vm_storage(settings):
                    database.update_image_action(action.id, status="success")
                    counts["processed"] += 1
                    continue
                certificate = payload_with_cached_image(settings, action.image_payload)
                result = direct_database.attach_land_certificate_image(
                    partner_id=action.partner_id,
                    land_id=action.target_key,
                    certificate=certificate,
                )
                database.update_image_action(
                    action.id,
                    status="success",
                    storage_file_id=result.storage_file_id,
                )
                cleanup_cached_image(settings, action.image_payload)
                counts["processed"] += 1
                continue

            counts["pending"] += 1
        except Exception as exc:
            error = _format_image_action_error(action, exc)
            logger.exception(error)
            database.update_image_action(action.id, status="failed", error=error)
            counts["failed"] += 1
            counts["errors"].append(error)

    if counts["failed"]:
        logger.error(
            "Mavuno image processing completed with failures: failed=%s processed=%s pending=%s errors=%s",
            counts["failed"],
            counts["processed"],
            counts["pending"],
            counts["errors"],
        )
    return counts


def _farmer_id_for_cache(mapped_payload: dict[str, Any], record_id: str | None) -> str | None:
    metadata = mapped_payload.get("mavuno_source_metadata") or {}
    return metadata.get("farm_id") or mapped_payload.get("odk_reference_id") or record_id


def _image_error_summary(errors: list[str]) -> str | None:
    if not errors:
        return None
    first_errors = errors[:3]
    suffix = "" if len(errors) <= 3 else f"; ... {len(errors) - 3} more image errors"
    return f"{len(errors)} image action(s) failed: {' | '.join(first_errors)}{suffix}"


def _format_image_action_error(action: ImageActionRecord, exc: Exception) -> str:
    filename = action.image_payload.get("filename") if isinstance(action.image_payload, dict) else None
    source = None
    if isinstance(action.image_payload, dict):
        source = action.image_payload.get("url") or action.image_payload.get("filename")
    return (
        "Image processing failed during attach; "
        f"action_id={action.id}; "
        f"label={action.image_label}; "
        f"target_model={action.target_model}; "
        f"target_key={action.target_key}; "
        f"partner_id={action.partner_id}; "
        f"filename={filename}; "
        f"source={source}; "
        f"reason={exc}"
    )
