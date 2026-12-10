from __future__ import annotations

from datetime import datetime, timezone
from hmac import compare_digest
from typing import Annotated
import logging
from time import perf_counter

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.responses import HTMLResponse, JSONResponse
import uvicorn

from .config import get_settings
from .database import ImageActionRecord, MavunoDatabase
from .odoo_direct_db import OdooDirectDatabase, _land_certificate_payload
from .image_payload import enrich_payload_images, remove_existing_land_certificate_images
from .image_storage import (
    cache_land_certificate_for_retry,
    cleanup_cached_image,
    land_certificate_uses_vm_storage,
    payload_with_cached_image,
)
from .schemas import (
    MavunoBatchImportRequest,
    MavunoBatchImportResponse,
    MavunoHealthResponse,
    MavunoImportTemplateResponse,
    MavunoLandInformationBatchUpdateRequest,
    MavunoLandInformationUpdateRequest,
    MavunoStorageInfo,
    MavunoStatusSummary,
)
from .payload_mapper import map_land_information, normalize_batch_record, normalize_payload
from .templates import build_template_response
from .status_dashboard import render_status_dashboard


settings = get_settings()
logger = logging.getLogger("uvicorn.error")
app = FastAPI(
    title="Mavuno Import API",
    version="0.1.0",
    description="Chunked Mavuno batch import API for OpenG2P ATI.",
)

# The OAN farmer registry: its routes take over the import paths, so they are added first.
GEN2 = settings.import_write_target == "gen2_intake"
if GEN2:
    from .gen2.api.app import install as install_gen2

    install_gen2(app)


def _decode_response_body(body: bytes) -> str:
    if not body:
        return ""
    return body.decode("utf-8", errors="replace")


def _log_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


@app.middleware("http")
async def log_api_responses(request: Request, call_next) -> Response:
    started_at = perf_counter()
    response = await call_next(request)
    body = b""
    async for chunk in response.body_iterator:
        body += chunk

    duration_ms = (perf_counter() - started_at) * 1000
    log_method = logger.error if response.status_code >= 400 else logger.info
    log_method(
        "Mavuno API response: timestamp=%s method=%s path=%s status_code=%s duration_ms=%.2f body=%s",
        _log_timestamp(),
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
        # A Gen 2 answer can hold farmers' ids and the reasons they were refused.
        "<not logged>" if GEN2 else _decode_response_body(body),
    )

    return Response(
        content=body,
        status_code=response.status_code,
        headers=dict(response.headers),
        media_type=response.media_type,
        background=response.background,
    )


@app.exception_handler(RequestValidationError)
async def log_validation_error(request: Request, exc: RequestValidationError) -> Response:
    logger.error(
        "Mavuno API validation error: timestamp=%s method=%s path=%s errors=%s",
        _log_timestamp(),
        request.method,
        request.url.path,
        # Without what was sent, which is personal data.
        [{"loc": item.get("loc"), "msg": item.get("msg")} for item in exc.errors()] if GEN2 else exc.errors(),
    )
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(HTTPException)
async def log_http_error(request: Request, exc: HTTPException) -> Response:
    logger.error(
        "Mavuno API HTTP error: timestamp=%s method=%s path=%s status_code=%s detail=%s",
        _log_timestamp(),
        request.method,
        request.url.path,
        exc.status_code,
        exc.detail,
    )
    return await http_exception_handler(request, exc)


@app.exception_handler(Exception)
async def log_unhandled_error(request: Request, exc: Exception) -> Response:
    logger.exception(
        "Mavuno API unhandled error: timestamp=%s method=%s path=%s",
        _log_timestamp(),
        request.method,
        request.url.path,
    )
    return JSONResponse(status_code=500, content={"detail": str(exc)})


def _database() -> MavunoDatabase:
    return MavunoDatabase(settings)


def _direct_database() -> OdooDirectDatabase:
    return OdooDirectDatabase(settings)


def _raise_api_error(exc: Exception) -> None:
    status_code = 400 if isinstance(exc, ValueError) else 500
    raise HTTPException(status_code=status_code, detail=str(exc)) from exc


def require_api_key(x_mavuno_api_key: Annotated[str | None, Header()] = None) -> None:
    auth_enabled = settings.auth_required or bool(settings.api_key)
    if not auth_enabled:
        return
    if not settings.api_key:
        raise HTTPException(status_code=500, detail="MAVUNO_API_KEY is not configured.")
    if not x_mavuno_api_key or not compare_digest(x_mavuno_api_key, settings.api_key):
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")


def _chunk_records(records, chunk_size):
    for start in range(0, len(records), chunk_size):
        yield start, records[start : start + chunk_size]


def _image_has_content(image: dict) -> bool:
    return bool(image.get("data_base64") or image.get("content"))


def _queue_image_actions(
    database: MavunoDatabase,
    *,
    settings,
    batch_reference: str | None,
    record_id: str | None,
    intake_id: int | None,
    partner_id: int | None,
    mapped_payload: dict,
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
    settings,
) -> dict[str, int]:
    counts = {"processed": 0, "pending": 0, "skipped": 0, "failed": 0}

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

    return counts


def _farmer_id_for_cache(mapped_payload: dict, record_id: str | None) -> str | None:
    metadata = mapped_payload.get("mavuno_source_metadata") or {}
    return metadata.get("farm_id") or mapped_payload.get("odk_reference_id") or record_id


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


@app.get("/mavuno/health", response_model=MavunoHealthResponse)
def health() -> MavunoHealthResponse:
    if not settings.database_configured:
        return MavunoHealthResponse(
            status="degraded",
            database_configured=False,
            database_reachable=False,
            storage_table=settings.database_table,
            default_import_xmlid=settings.mavuno_import_xmlid,
            detail="Database credentials are not configured.",
        )

    try:
        _database().health_check()
        return MavunoHealthResponse(
            status="ok",
            database_configured=True,
            database_reachable=True,
            storage_table=settings.database_table,
            default_import_xmlid=settings.mavuno_import_xmlid,
        )
    except Exception as exc:
        return MavunoHealthResponse(
            status="degraded",
            database_configured=True,
            database_reachable=False,
            storage_table=settings.database_table,
            default_import_xmlid=settings.mavuno_import_xmlid,
            detail=str(exc),
        )


@app.get("/mavuno/status", response_class=HTMLResponse, include_in_schema=False)
def status_dashboard() -> HTMLResponse:
    return HTMLResponse(render_status_dashboard())


@app.get(
    "/mavuno/status/summary",
    response_model=MavunoStatusSummary,
    dependencies=[Depends(require_api_key)],
)
def status_summary() -> MavunoStatusSummary:
    try:
        summary = _database().status_summary()
        return MavunoStatusSummary(
            generated_at=datetime.now(timezone.utc),
            **summary,
        )
    except Exception as exc:
        _raise_api_error(exc)


@app.get("/mavuno/importer", response_model=MavunoStorageInfo, dependencies=[Depends(require_api_key)])
def importer() -> MavunoStorageInfo:
    return MavunoStorageInfo(
        storage_table=settings.database_table,
        intake_enabled=settings.intake_enabled,
        intake_table=settings.intake_table,
        database_configured=settings.database_configured,
        auto_create_tables=settings.database_create_tables,
        default_import_xmlid=settings.mavuno_import_xmlid,
        import_write_target=settings.import_write_target,
        import_allow_updates=settings.import_allow_updates,
        async_import_enabled=settings.async_import_enabled,
    )


@app.get("/mavuno/imports/template", response_model=MavunoImportTemplateResponse, dependencies=[Depends(require_api_key)])
def import_template(import_xmlid: str | None = None) -> MavunoImportTemplateResponse:
    xmlid = import_xmlid or settings.mavuno_import_xmlid
    return MavunoImportTemplateResponse(**build_template_response(xmlid))


@app.post("/mavuno/imports/batch", response_model=MavunoBatchImportResponse, dependencies=[Depends(require_api_key)])
def import_batch(payload: MavunoBatchImportRequest) -> MavunoBatchImportResponse:
    xmlid = payload.import_xmlid or settings.mavuno_import_xmlid
    try:
        if settings.import_write_target not in {"staging", "odoo_direct"}:
            raise ValueError("MAVUNO_IMPORT_WRITE_TARGET must be 'staging' or 'odoo_direct'.")

        if settings.async_import_enabled:
            return _queue_batch_import(payload, xmlid)

        database = _database() if settings.import_write_target == "staging" else None
        direct_database = _direct_database() if settings.import_write_target == "odoo_direct" else None
        intake_database = _database() if settings.intake_enabled else None
        image_action_database = _database() if direct_database else None
        if database:
            database.ensure_schema()
        if intake_database:
            intake_database.ensure_intake_schema()
        if image_action_database:
            image_action_database.ensure_image_action_schema()

        chunks = []
        processed = 0
        succeeded = 0
        skipped = 0
        failed = 0
        queued_image_actions: list[ImageActionRecord] = []

        for chunk_index, (start, chunk_records) in enumerate(_chunk_records(payload.records, payload.chunk_size), start=1):
            chunk_results = []
            chunk_succeeded = 0
            chunk_skipped = 0
            chunk_failed = 0

            for offset, record in enumerate(chunk_records):
                raw_record = record.model_dump()
                raw_payload = raw_record.get("payload") or {}
                intake_id = None
                try:
                    if intake_database:
                        intake = intake_database.insert_intake_record(
                            batch_reference=payload.batch_reference,
                            import_xmlid=xmlid,
                            record_id=record.record_id,
                            write_target=settings.import_write_target,
                            raw_record=raw_record,
                            raw_payload=raw_payload,
                        )
                        intake_id = intake.id

                    if direct_database:
                        existing_certificate_land_ids = direct_database.existing_land_certificate_land_ids(
                            normalize_batch_record(raw_record)["payload"]
                        )
                        if existing_certificate_land_ids:
                            raw_payload = remove_existing_land_certificate_images(
                                raw_payload,
                                existing_certificate_land_ids,
                            )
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

                    if direct_database:
                        imported = direct_database.import_farmer(
                            mapped_payload,
                            allow_updates=settings.import_allow_updates,
                        )
                        if imported.skipped:
                            skipped_record = _database().insert_skipped_update(
                                batch_reference=payload.batch_reference,
                                import_xmlid=xmlid,
                                record_id=record.record_id,
                                write_target=settings.import_write_target,
                                matched_partner_id=imported.partner_id,
                                matched_partner_name=imported.partner_name,
                                raw_payload=raw_payload,
                                mapped_payload=mapped_payload,
                                reason=imported.reason or "Existing partner matched; updates are disabled.",
                            )
                            if intake_database and intake_id:
                                intake_database.update_intake_record(
                                    intake_id,
                                    status="skipped",
                                    enriched_payload=raw_payload,
                                    mapped_payload=mapped_payload,
                                    partner_id=imported.partner_id,
                                    partner_name=imported.partner_name,
                                    error=imported.reason,
                                )
                            chunk_skipped += 1
                            chunk_results.append(
                                {
                                    "index": start + offset,
                                    "record_id": record.record_id,
                                    "status": "skipped",
                                    "partner_id": imported.partner_id,
                                    "partner_name": imported.partner_name,
                                    "skipped_record_id": skipped_record.id,
                                    "reason": imported.reason,
                                }
                            )
                            continue

                        if intake_database and intake_id:
                            intake_database.update_intake_record(
                                intake_id,
                                status="success",
                                enriched_payload=raw_payload,
                                mapped_payload=mapped_payload,
                                partner_id=imported.partner_id,
                                partner_name=imported.partner_name,
                            )
                        if image_action_database:
                            queued_image_actions.extend(
                                _queue_image_actions(
                                    image_action_database,
                                    settings=settings,
                                    batch_reference=payload.batch_reference,
                                    record_id=record.record_id,
                                    intake_id=intake_id,
                                    partner_id=imported.partner_id,
                                    mapped_payload=mapped_payload,
                                )
                            )
                            for member_id, member_payload in imported.member_farmers:
                                queued_image_actions.extend(_queue_image_actions(
                                    image_action_database, settings=settings,
                                    batch_reference=payload.batch_reference, record_id=record.record_id,
                                    intake_id=intake_id, partner_id=member_id, mapped_payload=member_payload,
                                ))
                        chunk_succeeded += 1
                        chunk_results.append(
                            {
                                "index": start + offset,
                                "record_id": record.record_id,
                                "status": "success",
                                "partner_id": imported.partner_id,
                                "partner_name": imported.partner_name,
                            }
                        )
                        continue

                    stored = database.insert_record(
                        batch_reference=payload.batch_reference,
                        import_xmlid=xmlid,
                        record_id=record.record_id,
                        raw_payload=raw_payload,
                        mapped_payload=mapped_payload,
                    )
                    if intake_database and intake_id:
                        intake_database.update_intake_record(
                            intake_id,
                            status="success",
                            enriched_payload=raw_payload,
                            mapped_payload=mapped_payload,
                            stored_record_id=stored.id,
                            partner_name=stored.full_name,
                        )
                    chunk_succeeded += 1
                    chunk_results.append(
                        {
                            "index": start + offset,
                            "record_id": record.record_id,
                            "status": "success",
                            "stored_record_id": stored.id,
                            "partner_name": stored.full_name,
                        }
                    )
                except Exception as exc:
                    if intake_database and intake_id:
                        intake_database.update_intake_record(
                            intake_id,
                            status="failed",
                            error=str(exc),
                        )
                    chunk_failed += 1
                    chunk_results.append(
                        {
                            "index": start + offset,
                            "record_id": record.record_id,
                            "status": "failed",
                            "error": str(exc),
                        }
                    )
                    if payload.stop_on_error:
                        break

            chunk_result = {
                "requested": len(chunk_records),
                "processed": chunk_succeeded + chunk_skipped + chunk_failed,
                "succeeded": chunk_succeeded,
                "skipped": chunk_skipped,
                "queued": 0,
                "failed": chunk_failed,
                "results": chunk_results,
            }

            chunks.append(
                {
                    "chunk_index": chunk_index,
                    "requested": chunk_result["requested"],
                    "processed": chunk_result["processed"],
                    "succeeded": chunk_result["succeeded"],
                    "skipped": chunk_result["skipped"],
                    "queued": chunk_result["queued"],
                    "failed": chunk_result["failed"],
                    "results": chunk_result["results"],
                }
            )

            processed += chunk_result["processed"]
            succeeded += chunk_result["succeeded"]
            skipped += chunk_result["skipped"]
            failed += chunk_result["failed"]

            if payload.stop_on_error and chunk_result["failed"]:
                break

        image_action_counts = {"processed": 0, "pending": 0, "skipped": 0, "failed": 0}
        if image_action_database and direct_database and queued_image_actions:
            image_action_counts = _process_image_actions(
                queued_image_actions,
                database=image_action_database,
                direct_database=direct_database,
                settings=settings,
            )

        response = MavunoBatchImportResponse(
            batch_reference=payload.batch_reference,
            import_xmlid=xmlid,
            importer_id=None,
            storage_table=settings.database_table,
            total_records=len(payload.records),
            chunk_size=payload.chunk_size,
            chunk_count=len(chunks),
            processed=processed,
            succeeded=succeeded,
            skipped=skipped,
            queued=0,
            failed=failed,
            image_actions_queued=len(queued_image_actions),
            image_actions_processed=image_action_counts["processed"],
            image_actions_pending=image_action_counts["pending"],
            image_actions_skipped=image_action_counts["skipped"],
            image_actions_failed=image_action_counts["failed"],
            chunks=chunks,
        )
        logger.info(
            "Mavuno batch import response: timestamp=%s body=%s",
            _log_timestamp(),
            response.model_dump_json(),
        )
        return response
    except Exception as exc:
        _raise_api_error(exc)


@app.post(
    "/mavuno/imports/land-information",
    response_model=MavunoBatchImportResponse,
    dependencies=[Depends(require_api_key)],
)
def update_land_information(payload: MavunoLandInformationBatchUpdateRequest) -> MavunoBatchImportResponse:
    try:
        if settings.import_write_target != "odoo_direct":
            raise ValueError("Land information updates require MAVUNO_IMPORT_WRITE_TARGET='odoo_direct'.")
        if settings.async_import_enabled:
            return _queue_land_information_batch(payload)

        direct_database = _direct_database()
        image_action_database = _database()
        image_action_database.ensure_image_action_schema()

        chunks = []
        processed = 0
        succeeded = 0
        skipped = 0
        failed = 0
        total_image_actions_queued = 0
        total_image_actions_processed = 0
        total_image_actions_pending = 0
        total_image_actions_skipped = 0
        total_image_actions_failed = 0

        for chunk_index, (start, chunk_records) in enumerate(_chunk_records(payload.records, payload.chunk_size), start=1):
            chunk_results = []
            chunk_succeeded = 0
            chunk_skipped = 0
            chunk_failed = 0

            for offset, record in enumerate(chunk_records):
                try:
                    result = _process_land_information_update_record(
                        record,
                        batch_reference=payload.batch_reference,
                        intake_id=None,
                        direct_database=direct_database,
                        image_action_database=image_action_database,
                    )
                    if result["status"] == "success":
                        chunk_succeeded += 1
                    elif result["status"] == "skipped":
                        chunk_skipped += 1
                    else:
                        chunk_failed += 1
                    total_image_actions_queued += result.pop("image_actions_queued", 0)
                    total_image_actions_processed += result.pop("image_actions_processed", 0)
                    total_image_actions_pending += result.pop("image_actions_pending", 0)
                    total_image_actions_skipped += result.pop("image_actions_skipped", 0)
                    total_image_actions_failed += result.pop("image_actions_failed", 0)
                    result["index"] = start + offset
                    chunk_results.append(result)
                except Exception as exc:
                    chunk_failed += 1
                    chunk_results.append(
                        {
                            "index": start + offset,
                            "record_id": record.record_id,
                            "status": "failed",
                            "error": str(exc),
                        }
                    )
                    if payload.stop_on_error:
                        break

            chunk_processed = chunk_succeeded + chunk_skipped + chunk_failed
            chunks.append(
                {
                    "chunk_index": chunk_index,
                    "requested": len(chunk_records),
                    "processed": chunk_processed,
                    "succeeded": chunk_succeeded,
                    "skipped": chunk_skipped,
                    "queued": 0,
                    "failed": chunk_failed,
                    "results": chunk_results,
                }
            )
            processed += chunk_processed
            succeeded += chunk_succeeded
            skipped += chunk_skipped
            failed += chunk_failed
            if payload.stop_on_error and chunk_failed:
                break

        return MavunoBatchImportResponse(
            batch_reference=payload.batch_reference,
            import_xmlid=settings.mavuno_import_xmlid,
            importer_id=None,
            storage_table=settings.database_table,
            total_records=len(payload.records),
            chunk_size=payload.chunk_size,
            chunk_count=len(chunks),
            processed=processed,
            succeeded=succeeded,
            skipped=skipped,
            queued=0,
            failed=failed,
            image_actions_queued=total_image_actions_queued,
            image_actions_processed=total_image_actions_processed,
            image_actions_pending=total_image_actions_pending,
            image_actions_skipped=total_image_actions_skipped,
            image_actions_failed=total_image_actions_failed,
            chunks=chunks,
        )
    except Exception as exc:
        _raise_api_error(exc)


def _process_land_information_update_record(
    payload: MavunoLandInformationUpdateRequest,
    *,
    batch_reference: str | None,
    intake_id: int | None,
    direct_database: OdooDirectDatabase,
    image_action_database: MavunoDatabase,
) -> dict:
    raw_land_payload = {
        "farmer": {
            "production": {
                "land_information": payload.land_information,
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
    national_id_fields = normalize_payload({"farmer": {"national_id": payload.national_id.model_dump()}})

    result = direct_database.update_land_information(
        farm_id=payload.farm_id,
        national_id_fields=national_id_fields,
        land_information_ids=mapped_land_information,
    )

    image_action_counts = {"processed": 0, "pending": 0, "skipped": 0, "failed": 0}
    queued_image_actions: list[ImageActionRecord] = []
    if result.status == "success":
        queued_image_actions = _queue_image_actions(
            image_action_database,
            settings=settings,
            batch_reference=batch_reference,
            record_id=payload.record_id,
            intake_id=intake_id,
            partner_id=result.partner_id,
            mapped_payload={
                "mavuno_source_metadata": {"farm_id": payload.farm_id},
                "land_information_ids": mapped_land_information,
            },
        )
        if queued_image_actions:
            image_action_counts = _process_image_actions(
                queued_image_actions,
                database=image_action_database,
                direct_database=direct_database,
                settings=settings,
            )

    return {
        "record_id": payload.record_id,
        "status": result.status,
        "partner_id": result.partner_id,
        "partner_name": result.partner_name,
        "reason": result.reason,
        "error": None,
        "image_actions_queued": len(queued_image_actions),
        "image_actions_processed": image_action_counts["processed"],
        "image_actions_pending": image_action_counts["pending"],
        "image_actions_skipped": image_action_counts["skipped"],
        "image_actions_failed": image_action_counts["failed"],
    }


def _queue_batch_import(payload: MavunoBatchImportRequest, xmlid: str) -> MavunoBatchImportResponse:
    from .tasks import process_intake_record_task

    database = _database()
    database.ensure_intake_schema()

    chunks = []
    processed = 0
    queued = 0
    failed = 0

    for chunk_index, (start, chunk_records) in enumerate(_chunk_records(payload.records, payload.chunk_size), start=1):
        chunk_results = []
        chunk_queued = 0
        chunk_failed = 0

        for offset, record in enumerate(chunk_records):
            raw_record = record.model_dump()
            raw_payload = raw_record.get("payload") or {}
            try:
                intake = database.insert_intake_record(
                    batch_reference=payload.batch_reference,
                    import_xmlid=xmlid,
                    record_id=record.record_id,
                    write_target=settings.import_write_target,
                    raw_record=raw_record,
                    raw_payload=raw_payload,
                    status="queued",
                )
                process_intake_record_task.delay(intake.id)
                chunk_queued += 1
                chunk_results.append(
                    {
                        "index": start + offset,
                        "record_id": record.record_id,
                        "status": "queued",
                        "intake_id": intake.id,
                        "reason": "Record stored and queued for background import.",
                    }
                )
            except Exception as exc:
                chunk_failed += 1
                chunk_results.append(
                    {
                        "index": start + offset,
                        "record_id": record.record_id,
                        "status": "failed",
                        "error": str(exc),
                    }
                )
                if payload.stop_on_error:
                    break

        chunk_processed = chunk_queued + chunk_failed
        chunks.append(
            {
                "chunk_index": chunk_index,
                "requested": len(chunk_records),
                "processed": chunk_processed,
                "succeeded": 0,
                "skipped": 0,
                "queued": chunk_queued,
                "failed": chunk_failed,
                "results": chunk_results,
            }
        )
        processed += chunk_processed
        queued += chunk_queued
        failed += chunk_failed

        if payload.stop_on_error and chunk_failed:
            break

    response = MavunoBatchImportResponse(
        batch_reference=payload.batch_reference,
        import_xmlid=xmlid,
        importer_id=None,
        storage_table=settings.intake_table,
        total_records=len(payload.records),
        chunk_size=payload.chunk_size,
        chunk_count=len(chunks),
        processed=processed,
        succeeded=0,
        skipped=0,
        queued=queued,
        failed=failed,
        chunks=chunks,
    )
    logger.info(
        "Mavuno async batch queue response: timestamp=%s body=%s",
        _log_timestamp(),
        response.model_dump_json(),
    )
    return response


def _queue_land_information_batch(payload: MavunoLandInformationBatchUpdateRequest) -> MavunoBatchImportResponse:
    from .tasks import process_intake_record_task

    database = _database()
    database.ensure_intake_schema()

    chunks = []
    processed = 0
    queued = 0
    failed = 0

    for chunk_index, (start, chunk_records) in enumerate(_chunk_records(payload.records, payload.chunk_size), start=1):
        chunk_results = []
        chunk_queued = 0
        chunk_failed = 0

        for offset, record in enumerate(chunk_records):
            raw_record = record.model_dump()
            try:
                intake = database.insert_intake_record(
                    batch_reference=payload.batch_reference,
                    import_xmlid=settings.mavuno_import_xmlid,
                    record_id=record.record_id,
                    write_target="odoo_direct_land_information",
                    raw_record=raw_record,
                    raw_payload=raw_record,
                    status="queued",
                )
                process_intake_record_task.delay(intake.id)
                chunk_queued += 1
                chunk_results.append(
                    {
                        "index": start + offset,
                        "record_id": record.record_id,
                        "status": "queued",
                        "intake_id": intake.id,
                        "reason": "Land information record stored and queued for background import.",
                    }
                )
            except Exception as exc:
                chunk_failed += 1
                chunk_results.append(
                    {
                        "index": start + offset,
                        "record_id": record.record_id,
                        "status": "failed",
                        "error": str(exc),
                    }
                )
                if payload.stop_on_error:
                    break

        chunk_processed = chunk_queued + chunk_failed
        chunks.append(
            {
                "chunk_index": chunk_index,
                "requested": len(chunk_records),
                "processed": chunk_processed,
                "succeeded": 0,
                "skipped": 0,
                "queued": chunk_queued,
                "failed": chunk_failed,
                "results": chunk_results,
            }
        )
        processed += chunk_processed
        queued += chunk_queued
        failed += chunk_failed

        if payload.stop_on_error and chunk_failed:
            break

    return MavunoBatchImportResponse(
        batch_reference=payload.batch_reference,
        import_xmlid=settings.mavuno_import_xmlid,
        importer_id=None,
        storage_table=settings.intake_table,
        total_records=len(payload.records),
        chunk_size=payload.chunk_size,
        chunk_count=len(chunks),
        processed=processed,
        succeeded=0,
        skipped=0,
        queued=queued,
        failed=failed,
        chunks=chunks,
    )


def run() -> None:
    uvicorn.run(
        "mavuno_import_api.main:app",
        host=settings.mavuno_api_host,
        port=settings.mavuno_api_port,
        reload=settings.reload,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    run()
