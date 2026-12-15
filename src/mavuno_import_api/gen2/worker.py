"""What the Celery worker does with one row: prepare, deliver, then follow it."""
import logging
from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import create_engine, delete, select, update
from sqlalchemy.orm import Session

from .config import Settings
from .db import FarmerMap, Media, Submission, session_scope, utcnow
from .delivery import Delivery, FileToStore, Job, Outcome
from .errors import Code
from .media.files import MediaError, check_file, fetch, strip_ref
from .queue.jobs import check_later, claim_one, retry_later, transition
from .registry.partner_api import PartnerApi
from .registry.register import Register
from .states import PREPARE_STATES, RUNNABLE_STATES, TRACK_STATES, WRITE_STATES, State

_logger = logging.getLogger("mavuno_import_api.gen2.worker")
ALREADY_HELD = "already_held"


@dataclass
class Context:
    settings: Settings
    http: httpx.Client
    register: Register
    delivery: Delivery


def build_context(settings: Settings) -> Context:
    http = httpx.Client()
    # Read only, whatever the account is allowed: this service writes through the registry's APIs.
    engine = create_engine(settings.registry_database_url, pool_pre_ping=True,
                           execution_options={"postgresql_readonly": True})
    return make_context(settings, http, http, Register(engine, settings))


def make_context(settings: Settings, http: httpx.Client, registry_http: httpx.Client,
                 register: Register) -> Context:
    return Context(settings, http, register, Delivery(PartnerApi(settings, registry_http), register, settings))


# Files


def _blob(session: Session, media: Media) -> bytes:
    if media.blob is not None:
        return media.blob
    held = session.scalar(select(Media.blob).where(Media.sha256 == media.sha256, Media.blob.is_not(None))
                          .limit(1))
    if held is None:
        raise MediaError(Code.MEDIA_INVALID, "file bytes are missing")
    return held


def _keep_held_certificates(submission: Submission, rows: list[Media], context: Context) -> None:
    """A land whose certificate the registry already holds keeps it; the file is not fetched."""
    lands = {f"certificate-{land['land_ref']}": land.get("land_id")
             for land in (submission.mapped_payload or {}).get("sections", {}).get("farmer_lands", [])
             if land.get("land_ref") and land.get("land_id")}
    pending = [media for media in rows if media.ref in lands and media.fetched_at is None
               and media.error is None]
    if not pending:
        return
    held = context.register.lands_with_certificates(
        submission.pula_id, submission.foundational_id, [str(lands[media.ref]) for media in pending])
    for media in pending:
        if lands[media.ref] in held:
            media.error, media.required, media.source_url = ALREADY_HELD, False, None


def prepare(session: Session, submission: Submission, context: Context) -> None:
    """Hold every file, then freeze the payload: from here what is sent never changes."""
    settings = context.settings
    rows = list(session.scalars(select(Media).where(Media.submission_id == submission.id)))
    _keep_held_certificates(submission, rows, context)
    for media in rows:
        if media.fetched_at is not None or media.error is not None or media.source_url is None:
            continue
        try:
            checked = check_file(fetch(media.source_url, context.http, settings), settings)
        except MediaError as error:
            if error.transient and submission.attempts + 1 < settings.max_attempts:
                retry_later(session, submission, settings, code=error.code.value, detail=error.detail,
                            retry_state=State(submission.state))
                return
            media.error = error.code.value
        else:
            held = session.scalar(select(Media.id).where(Media.sha256 == checked.sha256,
                                                         Media.blob.is_not(None)).limit(1))
            media.sha256, media.mime, media.size = checked.sha256, checked.mime, len(checked.content)
            media.blob = None if held else checked.content
            media.fetched_at = utcnow()
        media.source_url = None
    if submission.state != State.MEDIA_READY.value:
        transition(session, submission, State.MEDIA_READY)

    failed = [media for media in rows if media.error and media.required]
    if failed:
        # An owned land's certificate is required: without a usable one the farmer is not sent.
        # Pula re-sends the record, with a freshly signed link if the old one expired.
        transition(session, submission, State.REJECTED, error_code=failed[0].error,
                   error_detail="; ".join(f"{media.ref}: {media.error} (required file)" for media in failed))
        cascade(session, submission)
        return
    payload, warnings = submission.mapped_payload, list(submission.warnings)
    for media in rows:
        if media.error == ALREADY_HELD:
            payload = strip_ref(payload, media.ref)  # the land keeps the certificate it has
        elif media.error:
            # Any other file (the farmer's photo) is dropped; it never fails the farmer.
            payload = strip_ref(payload, media.ref)
            warnings.append({"code": media.error, "field": media.ref, "message": "file dropped"})
    submission.mapped_payload, submission.warnings, submission.frozen_at = payload, warnings, utcnow()
    transition(session, submission, State.READY)


# Delivery


def _stored_before(session: Session, submission: Submission, media: Media) -> str | None:
    """The document id of the same file, if this farmer has it in the register already.

    Uploading it again would give it a new id, and an update would look like a change.
    """
    earlier = session.execute(
        select(Submission.delivery, Media.ref).join(Media, Media.submission_id == Submission.id).where(
            Submission.pula_id == submission.pula_id, Submission.id != submission.id,
            Submission.state == State.REGISTERED.value, Media.sha256 == media.sha256)
        .order_by(Submission.id.desc()))
    return next((found for delivery, ref in earlier
                 if (found := ((delivery or {}).get("documents") or {}).get(ref))), None)


def job_of(session: Session, submission: Submission) -> Job:
    done, files = deepcopy(submission.delivery or {}), []
    documents = done.setdefault("documents", {})
    for media in session.scalars(select(Media).where(Media.submission_id == submission.id,
                                                     Media.error.is_(None))):
        if media.ref in documents:
            continue
        if held := _stored_before(session, submission, media):
            documents[media.ref] = held
            continue
        files.append(FileToStore(media.ref, _blob(session, media), media.mime or "application/octet-stream",
                                 f"{media.ref}.{(media.mime or '').rsplit('/', 1)[-1]}"))
    return Job(submission.message_id, submission.pula_id, submission.role,
               deepcopy(submission.mapped_payload), files, done)


def _save(submission_id: int, done: dict[str, Any]) -> None:
    with session_scope() as session:
        session.execute(update(Submission).where(Submission.id == submission_id).values(
            delivery=deepcopy(done)))


def apply(session: Session, submission: Submission, outcome: Outcome, context: Context) -> list[int]:
    """Write down what came of a delivery. The ids of the rows this releases."""
    settings = context.settings
    if outcome.operation:
        submission.operation = outcome.operation
    if left_out := (submission.delivery or {}).get("left_out"):
        warning = {"code": "not_changeable", "field": ", ".join(left_out),
                   "message": "the registry's screens do not let these be changed; left as they are"}
        if warning not in submission.warnings:
            submission.warnings = [*submission.warnings, warning]
    if outcome.kind == "sent":
        if submission.state not in TRACK_STATES:
            # An update's sections wait for their change requests' decisions as soon as they are sent.
            transition(session, submission, State.PENDING_APPROVAL if outcome.operation == "updated"
                       else State.SENT)
        else:
            submission.attempts = 0
        check_later(submission, settings.track_interval_seconds)
    elif outcome.kind == "finished":
        return registered(session, submission, outcome)
    elif outcome.kind == "waiting":
        transition(session, submission, State.WAITING_FOR_HEAD)
    elif outcome.kind == "skipped":
        transition(session, submission, State.SKIPPED, error_detail=outcome.detail)
        cascade(session, submission)
    elif outcome.kind == "refused":
        state = State.REJECTED_BY_REVIEWER if outcome.code == Code.REVIEWER_REJECTED else State.REJECTED
        transition(session, submission, state, error_code=outcome.code.value if outcome.code else None,
                   error_detail=outcome.detail)
        cascade(session, submission)
    else:
        state = State(submission.state) if submission.state in TRACK_STATES else State.WRITE_FAILED
        retry_later(session, submission, settings, code=Code.TRANSIENT.value, detail=outcome.detail or "",
                    retry_state=state)
        if submission.state == State.DEAD.value:
            cascade(session, submission)
    return []


def registered(session: Session, submission: Submission, record: Any) -> list[int]:
    """In the registry as sent. An update written on a form names no record: the farmer's own
    submission follows the form into the register."""
    submission.internal_record_id = record.internal_record_id
    submission.functional_record_id = record.functional_record_id
    if submission.role != "land_update" and record.internal_record_id:
        session.execute(delete(FarmerMap).where(FarmerMap.internal_record_id == record.internal_record_id,
                                                FarmerMap.pula_id != submission.pula_id))
        session.merge(FarmerMap(
            pula_id=submission.pula_id, reference_id=submission.reference_id,
            internal_record_id=record.internal_record_id, functional_record_id=record.functional_record_id,
            household_internal_record_id=record.household_internal_record_id,
            is_head=submission.role == "head"))
    transition(session, submission, State.REGISTERED)
    return release(session, submission)


def track_form(session: Session, submission: Submission, context: Context) -> list[int]:
    """Follow a new farmer: its message, then the form made from it, then the register."""
    if not submission.delivery.get("submission_id"):
        form, failure = context.register.ingested(context.settings.sender_id, submission.message_id)
        if failure:
            transition(session, submission, State.REJECTED, error_code=Code.REGISTRY_REJECTED.value,
                       error_detail=failure)
            cascade(session, submission)
            return []
        if form is None:
            check_later(submission, context.settings.track_interval_seconds)
            return []
        submission.delivery = {**submission.delivery, "submission_id": form}
    seen = context.register.progress(str(submission.delivery["submission_id"]), submission.pula_id)
    if seen.stage == "registered":
        documents = context.register.documents(str(seen.internal_record_id),
                                               submission.mapped_payload["sections"])
        submission.delivery = {**submission.delivery, "documents": {
            **(submission.delivery.get("documents") or {}), **documents}}
        return registered(session, submission, seen)
    if seen.stage in ("rejected", "gone"):
        rejected = seen.stage == "rejected"
        transition(session, submission, State.REJECTED_BY_REVIEWER if rejected else State.REJECTED,
                   error_code=(Code.REVIEWER_REJECTED if rejected else Code.REGISTRY_REJECTED).value,
                   error_detail=seen.detail)
        cascade(session, submission)
        return []
    wanted = {"draft": State.HELD_AS_DRAFT, "pending_approval": State.PENDING_APPROVAL}.get(seen.stage)
    if wanted is not None and submission.state != wanted.value:
        draft = wanted == State.HELD_AS_DRAFT
        transition(session, submission, wanted, error_detail=seen.detail,
                   error_code=Code.NEEDS_COMPLETION.value if draft else None)
    check_later(submission, context.settings.track_interval_seconds)
    return []


# Households


def release(session: Session, head: Submission) -> list[int]:
    released = []
    for dependent in session.scalars(select(Submission).where(
            Submission.depends_on_submission_id == head.id,
            Submission.state == State.WAITING_FOR_HEAD.value)):
        transition(session, dependent, State.VALIDATED, detail={"released_by": head.id})
        released.append(dependent.id)
    return released


def cascade(session: Session, head: Submission) -> None:
    """Dependents of a head that will not be registered fail with its reason."""
    for dependent in session.scalars(select(Submission).where(
            Submission.depends_on_submission_id == head.id,
            Submission.state == State.WAITING_FOR_HEAD.value)):
        transition(session, dependent, State.REJECTED, error_code=Code.HEAD_NOT_REGISTERED.value,
                   error_detail=f"head {head.pula_id}: {head.state} ({head.error_code})")


def _head_is_with_staff(session: Session, submission: Submission) -> bool:
    """The head is in the registry, on a form or in approval: people take the time they take."""
    if submission.depends_on_submission_id is None:
        return False
    return session.get_one(Submission, submission.depends_on_submission_id).state in TRACK_STATES


def sweep_waiting(session: Session, context: Context) -> None:
    """Heads sent some other way are looked up in the register; waits end at the timeout."""
    settings = context.settings
    deadline = utcnow() - timedelta(days=settings.head_wait_timeout_days)
    waiting = session.scalars(select(Submission).where(
        Submission.state == State.WAITING_FOR_HEAD.value, Submission.next_attempt_at <= utcnow())
        .limit(settings.dispatch_batch_size).with_for_update(skip_locked=True))
    for submission in waiting:
        if submission.depends_on_submission_id is None and \
                context.register.head_is_registered(submission.head_pula_id or ""):
            transition(session, submission, State.VALIDATED)
        elif submission.created_at < deadline and not _head_is_with_staff(session, submission):
            transition(session, submission, State.REJECTED, error_code=Code.HEAD_NOT_REGISTERED.value,
                       error_detail=f"head {submission.head_pula_id} not registered in time")
        else:
            check_later(submission, settings.dispatch_interval_seconds)


def _step(submission_id: int, context: Context) -> list[int]:
    with session_scope() as session:
        submission = session.get_one(Submission, submission_id)
        if submission.state in PREPARE_STATES:
            prepare(session, submission, context)
    with session_scope() as session:
        submission = session.get_one(Submission, submission_id)
        state = submission.state
        if state in TRACK_STATES and not {"submission_id", "correlation_id"}.isdisjoint(
                submission.delivery or {}):
            return track_form(session, submission, context)
        if not (state in TRACK_STATES or (state in WRITE_STATES and submission.next_attempt_at <= utcnow())):
            return []
        job = job_of(session, submission)
    # Nothing is locked or open here: this is where the registry is called.
    outcome = context.delivery.run(job, lambda done: _save(submission_id, done))
    with session_scope() as session:
        submission = session.get_one(Submission, submission_id, with_for_update=True)
        submission.delivery = deepcopy(job.done)
        if submission.state != state:  # cancelled or replaced while it was being sent
            return []
        return apply(session, submission, outcome, context)


def process(submission_id: int, context: Context) -> list[int]:
    """Run one row as far as it can go. Returns the rows it released."""
    settings = context.settings
    with session_scope() as session:
        if not claim_one(session, submission_id, RUNNABLE_STATES, settings.lease_seconds):
            return []
    try:
        return _step(submission_id, context)
    except Exception as error:
        _logger.exception("submission %s failed", submission_id)
        with session_scope() as session:
            # Counted like any failure, so a broken row cannot run forever.
            submission = session.get_one(Submission, submission_id)
            if submission.state in RUNNABLE_STATES:
                retry_later(session, submission, settings, code=Code.TRANSIENT.value,
                            detail=type(error).__name__, retry_state=State(submission.state))
                if submission.state == State.DEAD.value:
                    cascade(session, submission)
        return []
