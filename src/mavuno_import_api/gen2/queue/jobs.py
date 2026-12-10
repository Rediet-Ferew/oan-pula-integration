"""The Postgres queue. The submission row is the only source of truth.

Claiming takes a lease rather than holding a transaction open, so a crashed
worker's row runs again when the lease ends and no network call happens inside a
row lock. Celery only delivers ids; a duplicate delivery finds the row leased.
"""
from collections.abc import Collection
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from ..config import Settings
from ..db import Event, Submission, utcnow
from ..states import State


def due(session: Session, states: Collection[str], limit: int) -> list[int]:
    """Rows ready to run and not leased: what the periodic dispatch hands to Celery."""
    moment = utcnow()
    return list(session.scalars(
        select(Submission.id)
        .where(Submission.state.in_(states), Submission.next_attempt_at <= moment,
               or_(Submission.locked_until.is_(None), Submission.locked_until < moment))
        .order_by(Submission.next_attempt_at, Submission.id).limit(limit)))


def claim_one(session: Session, submission_id: int, states: Collection[str], lease_seconds: int) -> bool:
    """Lease one row, or False when it has moved on or another worker holds it."""
    moment = utcnow()
    held = session.scalar(
        select(Submission.id)
        .where(Submission.id == submission_id, Submission.state.in_(states),
               Submission.next_attempt_at <= moment,
               or_(Submission.locked_until.is_(None), Submission.locked_until < moment))
        .with_for_update(skip_locked=True))
    if held is None:
        return False
    session.execute(update(Submission).where(Submission.id == submission_id)
                    .values(locked_until=moment + timedelta(seconds=lease_seconds)))
    return True


def check_later(submission: Submission, seconds: int) -> None:
    submission.locked_until = None
    submission.next_attempt_at = utcnow() + timedelta(seconds=seconds)


def transition(session: Session, submission: Submission, to_state: State, *, actor: str = "worker",
               error_code: str | None = None, error_detail: str | None = None,
               detail: dict[str, Any] | None = None) -> None:
    session.add(Event(submission_id=submission.id, intake_id=submission.intake_id, actor=actor,
                      from_state=submission.state, to_state=to_state.value,
                      detail={**(detail or {}), **({"error_code": error_code} if error_code else {})}))
    submission.state = to_state.value
    submission.error_code, submission.error_detail = error_code, error_detail
    submission.attempts = 0
    submission.locked_until = None
    submission.next_attempt_at = utcnow()


def backoff_seconds(attempts: int, settings: Settings) -> int:
    return min(settings.backoff_base_seconds * 2 ** max(attempts - 1, 0), settings.backoff_max_seconds)


def retry_later(session: Session, submission: Submission, settings: Settings, *, code: str, detail: str,
                retry_state: State) -> None:
    """Back off, or give up after the last attempt."""
    attempts = submission.attempts + 1
    if attempts >= settings.max_attempts:
        transition(session, submission, State.DEAD, error_code=code, error_detail=detail)
        return
    if submission.state != retry_state.value:
        session.add(Event(submission_id=submission.id, intake_id=submission.intake_id, actor="worker",
                          from_state=submission.state, to_state=retry_state.value,
                          detail={"error_code": code}))
    submission.state = retry_state.value
    submission.attempts = attempts
    submission.error_code, submission.error_detail = code, detail
    submission.locked_until = None
    submission.next_attempt_at = utcnow() + timedelta(seconds=backoff_seconds(attempts, settings))
