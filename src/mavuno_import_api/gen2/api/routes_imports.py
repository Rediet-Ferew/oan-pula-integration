import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Body, Depends
from fastapi.openapi.models import Example
from sqlalchemy.exc import IntegrityError

from ..config import get_settings
from ..contract.models import BatchRequest, BatchResponse, ChunkResult, LandUpdateRequest, RecordResult
from ..db import session_scope
from ..intake import receive, receive_land
from ..tasks import enqueue
from .auth import require_api_key

router = APIRouter(prefix="/mavuno/imports", dependencies=[Depends(require_api_key)])
EXAMPLES = Path(__file__).parents[1] / "examples"


def examples(*named: tuple[str, str]) -> dict[str, Example]:
    """Swagger's sample requests, from examples/. Synthetic records only."""
    found: dict[str, Example] = {}
    for title, name in named:
        path = EXAMPLES / f"{name}.json"
        if path.exists():
            found[title] = {"value": json.loads(path.read_text(encoding="utf-8"))}
    return found


def _receive_one(request: BatchRequest, index: int, kind: str) -> RecordResult:
    record = request.records[index]

    def attempt() -> RecordResult:
        with session_scope() as session:
            return receive(session, index=index, batch_reference=request.batch_reference,
                           record_id=record.record_id, payload=record.payload, settings=get_settings(),
                           today=datetime.now(UTC).date(), kind=kind)

    try:
        result = attempt()
    except IntegrityError:
        # A concurrent request stored the same farmer first; the second pass sees it.
        result = attempt()
    enqueue(result.submission_ids)
    return result


def _response(request: BatchRequest | LandUpdateRequest, results: list[RecordResult]) -> BatchResponse:
    chunks: list[ChunkResult] = []
    for start in range(0, len(results), request.chunk_size):
        part = results[start:start + request.chunk_size]
        queued = sum(result.status == "queued" for result in part)
        chunks.append(ChunkResult(chunk_index=len(chunks), requested=len(part), processed=len(part),
                                  queued=queued, failed=len(part) - queued, results=part))
    queued = sum(chunk.queued for chunk in chunks)
    return BatchResponse(batch_reference=request.batch_reference, total_records=len(request.records),
                         chunk_size=request.chunk_size, chunk_count=len(chunks), processed=len(results),
                         queued=queued, failed=len(results) - queued, chunks=chunks)


def _receive_all(request: BatchRequest, kind: str) -> BatchResponse:
    results: list[RecordResult] = []
    for index in range(len(request.records)):
        results.append(_receive_one(request, index, kind))
        if request.stop_on_error and results[-1].status == "rejected":
            break
    return _response(request, results)


@router.post("/batch", response_model=BatchResponse)
def import_batch(request: Annotated[BatchRequest, Body(openapi_examples=examples(
        ("Create a farmer", "farmer"), ("Update by farm_id", "farmer-update"),
        ("A household", "household")))]) -> BatchResponse:
    """Create a farmer, or update it when its farm_id is already registered."""
    return _receive_all(request, "farmer")


@router.post("/update", response_model=BatchResponse)
def update_farmer(request: Annotated[BatchRequest, Body(openapi_examples=examples(
        ("Update a registered farmer", "farmer-update")))]) -> BatchResponse:
    """Update a registered farmer, found by farm_id or national ID. Never creates one.

    The farm_id is the farmer's Mavuno ID and is never changed: a farmer registered under a
    different farm_id is refused (farmer_mismatch). A farmer with no farm_id yet gets the one sent.
    """
    return _receive_all(request, "update")


@router.post("/land-information", response_model=BatchResponse)
def land_information(request: Annotated[LandUpdateRequest, Body(openapi_examples=examples(
        ("Add a land", "land-information")))]) -> BatchResponse:
    """Add or update lands of a registered farmer. Never creates a farmer."""
    results: list[RecordResult] = []
    for index, record in enumerate(request.records):
        with session_scope() as session:
            result = receive_land(session, index=index, batch_reference=request.batch_reference,
                                  record=record, settings=get_settings(), today=datetime.now(UTC).date())
        enqueue(result.submission_ids)
        results.append(result)
        if request.stop_on_error and result.status == "rejected":
            break
    return _response(request, results)
