from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from ..crosswalk.loader import in_use, invalidate
from ..db import Event, Submission, session_scope
from ..queue.jobs import transition
from ..states import REQUEUE_STATES, TERMINAL_STATES, TRACK_STATES, State
from .auth import require_admin_key
from .dashboard import PAGE

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin_key)])


@router.post("/submissions/{submission_id}/requeue")
def requeue(submission_id: int, actor: str = "admin") -> dict[str, Any]:
    with session_scope() as session:
        submission = session.get(Submission, submission_id, with_for_update=True)
        if submission is None:
            raise HTTPException(status_code=404, detail="No such submission.")
        if submission.state not in REQUEUE_STATES:
            raise HTTPException(status_code=409, detail=f"Cannot requeue from {submission.state}.")
        to_state = State.READY if submission.frozen_at else State.VALIDATED
        transition(session, submission, to_state, actor=actor, detail={"requeue": True})
        return {"id": submission.id, "state": submission.state}


@router.post("/submissions/{submission_id}/cancel")
def cancel(submission_id: int, actor: str = "admin") -> dict[str, Any]:
    with session_scope() as session:
        submission = session.get(Submission, submission_id, with_for_update=True)
        if submission is None:
            raise HTTPException(status_code=404, detail="No such submission.")
        if submission.state in TERMINAL_STATES:
            raise HTTPException(status_code=409, detail=f"Cannot cancel from {submission.state}.")
        if submission.state in TRACK_STATES:
            raise HTTPException(status_code=409, detail=(
                "The registry holds this record; reject or approve it there, and this follows."))
        transition(session, submission, State.CANCELLED, actor=actor)
        return {"id": submission.id, "state": submission.state}


@router.post("/crosswalk/reload")
def crosswalk_reload() -> dict[str, int]:
    invalidate()
    with session_scope() as session:
        table = in_use(session)
    return {"codes": len(table.codes), "kebeles": len(table.geo_by_code)}


@router.get("/submissions/{submission_id}/events")
def events(submission_id: int) -> list[dict[str, Any]]:
    with session_scope() as session:
        rows = session.scalars(select(Event).where(Event.submission_id == submission_id).order_by(Event.id))
        return [{"at": row.created_at, "actor": row.actor, "from": row.from_state, "to": row.to_state,
                 "detail": row.detail} for row in rows]




dashboard_router = APIRouter()


@dashboard_router.get("/mavuno/status", response_class=HTMLResponse, include_in_schema=False)
def dashboard() -> str:
    return PAGE
