from __future__ import annotations

from datetime import datetime, timezone
from hmac import compare_digest
from typing import Annotated
import logging
from time import perf_counter

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.responses import JSONResponse
import uvicorn

from .config import get_settings
from .database import MavunoDatabase
from .odoo_direct_db import OdooDirectDatabase
from .image_payload import enrich_payload_images
from .schemas import (
    MavunoBatchImportRequest,
    MavunoBatchImportResponse,
    MavunoHealthResponse,
    MavunoImportTemplateResponse,
    MavunoStorageInfo,
)
from .payload_mapper import normalize_batch_record
from .templates import build_template_response


settings = get_settings()
logger = logging.getLogger("uvicorn.error")
app = FastAPI(
    title="Mavuno Import API",
    version="0.1.0",
    description="Chunked Mavuno batch import API for OpenG2P ATI.",
)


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
        _decode_response_body(body),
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
        exc.errors(),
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

        database = _database() if settings.import_write_target == "staging" else None
        direct_database = _direct_database() if settings.import_write_target == "odoo_direct" else None
        intake_database = _database() if settings.intake_enabled else None
        if database:
            database.ensure_schema()
        if intake_database:
            intake_database.ensure_intake_schema()

        chunks = []
        processed = 0
        succeeded = 0
        skipped = 0
        failed = 0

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
            failed=failed,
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
