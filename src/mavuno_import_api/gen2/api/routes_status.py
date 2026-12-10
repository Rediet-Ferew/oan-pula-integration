from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import Intake, Submission, session_scope, utcnow
from ..reports.failures import as_csv, failures
from .auth import require_api_key

router = APIRouter(prefix="/mavuno/imports", dependencies=[Depends(require_api_key)])


def _submission(row: Submission) -> dict[str, Any]:
    return {"pula_id": row.pula_id, "role": row.role, "state": row.state, "operation": row.operation,
            "error_code": row.error_code,
            "error_detail": row.error_detail, "functional_record_id": row.functional_record_id,
            "warnings": row.warnings, "updated_at": row.updated_at}


def _intake(session: Session, intake: Intake) -> dict[str, Any]:
    submissions = session.scalars(select(Submission).where(Submission.intake_id == intake.id)
                                  .order_by(Submission.member_index))
    return {"intake_id": intake.id, "record_id": intake.record_id, "farm_id": intake.farm_id,
            "batch_reference": intake.batch_reference, "status": intake.status,
            "received_at": intake.received_at, "errors": intake.errors, "warnings": intake.warnings,
            "submissions": [_submission(row) for row in submissions]}


# Registered before /{intake_id} so these paths are not read as an id.
@router.get("/summary")
def summary() -> dict[str, Any]:
    with session_scope() as session:
        states = {state: count for state, count in session.execute(
            select(Submission.state, func.count()).group_by(Submission.state))}
        intakes = {status: count for status, count in session.execute(
            select(Intake.status, func.count()).group_by(Intake.status))}
    return {"source": "mavuno", "generated_at": utcnow(),
            "imports": {"total": sum(intakes.values()), "counts": intakes},
            "submissions": {"total": sum(states.values()), "counts": states}}


@router.get("/failures")
def failure_export(since: datetime | None = None, format: str = "json") -> Any:
    with session_scope() as session:
        rows = failures(session, since)
    if format == "csv":
        return Response(as_csv(rows), media_type="text/csv", headers={
            "Content-Disposition": "attachment; filename=pula-failures.csv"})
    return rows


@router.get("/by-farm-id/{farm_id}")
def by_farm_id(farm_id: str) -> list[dict[str, Any]]:
    with session_scope() as session:
        rows = session.scalars(select(Intake).where(Intake.farm_id == farm_id).order_by(Intake.id)).all()
        if not rows:
            raise HTTPException(status_code=404, detail="No record for this farm_id.")
        return [_intake(session, row) for row in rows]


@router.get("/batches/{batch_reference}")
def by_batch(batch_reference: str) -> dict[str, Any]:
    with session_scope() as session:
        rows = session.scalars(select(Intake).where(Intake.batch_reference == batch_reference)
                               .order_by(Intake.id)).all()
        if not rows:
            raise HTTPException(status_code=404, detail="No such batch.")
        return {"batch_reference": batch_reference, "records": [_intake(session, row) for row in rows]}


@router.get("/{intake_id:int}")
def by_intake(intake_id: int) -> dict[str, Any]:
    with session_scope() as session:
        intake = session.get(Intake, intake_id)
        if intake is None:
            raise HTTPException(status_code=404, detail="No such intake.")
        return _intake(session, intake)
