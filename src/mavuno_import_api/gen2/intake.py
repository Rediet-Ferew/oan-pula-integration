"""Receive a Pula record: validate, apply the re-send rules, and store it."""
import hashlib
import json
from datetime import date
from typing import Any

from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .config import Settings
from .contract.models import FarmerRecord, LandUpdateRecord, RecordResult
from .crosswalk.loader import cached
from .db import Event, FarmerMap, Intake, Media, Submission, utcnow
from .errors import Code, Issue
from .mapping.farmer import map_land_update, map_record
from .mapping.result import MappedFarmer
from .media.files import MediaError, check_file, decode_base64, redact_url
from .queue.jobs import transition
from .states import ACTIVE_STATES, TRACK_STATES, State


def redacted(node: Any) -> Any:
    """The payload without URL credentials or file bytes.

    Hashing this rather than the raw payload means a re-send whose presigned
    URLs were merely renewed still counts as the same record.
    """
    if isinstance(node, dict):
        return {key: (hashlib.sha256(str(value).encode()).hexdigest() if key == "data_base64" else
                      redacted(value)) for key, value in node.items()}
    if isinstance(node, list):
        return [redacted(item) for item in node]
    if isinstance(node, str) and node.startswith(("http://", "https://")):
        return redact_url(node)
    if isinstance(node, str) and node.startswith("data:"):
        return hashlib.sha256(node.encode()).hexdigest()
    return node


def payload_hash(clean_payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(clean_payload, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def _contract_issues(error: ValidationError) -> list[Issue]:
    return [Issue(Code.CONTRACT_INVALID, ".".join(str(part) for part in item["loc"]), item["msg"])
            for item in error.errors(include_input=False)]


def _rejected(session: Session, *, index: int, batch_reference: str | None, record_id: str | None,
              farm_id: str | None, raw: dict[str, Any], sha: str, issues: list[Issue],
              warnings: list[Issue] | None = None, kind: str = "farmer") -> RecordResult:
    intake = Intake(batch_reference=batch_reference, record_id=record_id, farm_id=farm_id, status="rejected",
                    kind=kind,
                    raw_payload=raw, payload_sha256=sha, errors=[issue.as_dict() for issue in issues],
                    warnings=[issue.as_dict() for issue in warnings or []])
    session.add(intake)
    session.flush()
    session.add(Event(intake_id=intake.id, actor="api", to_state="rejected",
                      detail={"codes": sorted({issue.code.value for issue in issues})}))
    first = issues[0]
    return RecordResult(index=index, record_id=record_id, status="rejected", intake_id=intake.id,
                        reason=first.code.value, error=f"{first.field}: {first.message}",
                        errors=[issue.as_dict() for issue in issues],
                        warnings=[issue.as_dict() for issue in warnings or []])


def _resend_issues(session: Session, farmers: list[MappedFarmer],
                   update: bool) -> tuple[list[Issue], list[Submission]]:
    """What stops this record, and the unwritten submissions it replaces.

    Only records still on their way are checked here; the worker checks the live
    register, which also knows of farmers linked to a farm_id through /update.
    """
    issues: list[Issue] = []
    ids = [farmer.pula_id for farmer in farmers]
    replaced = list(session.scalars(select(Submission).where(
        Submission.pula_id.in_(ids), Submission.role != "land_update",
        Submission.state.in_(ACTIVE_STATES)).with_for_update()))
    fins = {farmer.foundational_id: farmer.pula_id for farmer in farmers if farmer.foundational_id}
    holders = () if update else session.scalars(select(Submission).where(
        Submission.foundational_id.in_(fins), Submission.pula_id.not_in(ids),
        Submission.role != "land_update", Submission.state.in_(ACTIVE_STATES)))
    # A payload the registry already holds can't be replaced from here: it is decided there.
    for held in [row for row in replaced if row.state in TRACK_STATES]:
        issues.append(Issue(Code.IN_REGISTRY_REVIEW, "farm_id",
                            f"the previous payload for farmer {held.pula_id} is awaiting the registry's "
                            "approval; send this again once it is registered"))
    replaced = [row for row in replaced if row.state not in TRACK_STATES]
    for holder in holders:
        issues.append(Issue(Code.ID_DUPLICATE, fins[holder.foundational_id or ""],
                            f"national ID is already held by farmer {holder.pula_id}"))
    return issues, replaced


def _supersede(session: Session, replaced: list[Submission]) -> None:
    """A replaced head takes its waiting dependents with it; the new record brings its own."""
    pending = list(replaced)
    while pending:
        submission = pending.pop()
        if submission.state == State.SUPERSEDED.value:
            continue
        transition(session, submission, State.SUPERSEDED, actor="api", error_code=Code.SUPERSEDED.value,
                   error_detail="replaced by a newer payload for this farmer")
        pending += session.scalars(select(Submission).where(
            Submission.depends_on_submission_id == submission.id,
            Submission.state == State.WAITING_FOR_HEAD.value)).all()


def _dependency(session: Session, farmer: MappedFarmer, head: Submission | None) -> tuple[State, int | None]:
    """A separately sent member names its head by farm id or by reference id (Q5).

    The enricher looks the head up by pula_id, so that is what the message must carry.
    """
    if farmer.role == "head":
        return State.VALIDATED, None
    if head is not None:
        return State.WAITING_FOR_HEAD, head.id
    named = farmer.head_pula_id
    known = session.scalar(select(FarmerMap).where(or_(FarmerMap.pula_id == named,
                                                       FarmerMap.reference_id == named)))
    if known is not None:
        farmer.payload["head_pula_id"] = farmer.head_pula_id = known.pula_id
        return State.VALIDATED, None
    pending = session.scalar(select(Submission).where(
        or_(Submission.pula_id == named, Submission.reference_id == named),
        Submission.state.in_(ACTIVE_STATES)))
    if pending is None:
        return State.WAITING_FOR_HEAD, None
    farmer.payload["head_pula_id"] = farmer.head_pula_id = pending.pula_id
    return State.WAITING_FOR_HEAD, pending.id


def _store_media(session: Session, submission: Submission, farmer: MappedFarmer, settings: Settings) -> None:
    """Inline files are decoded now; URLs are fetched by the worker straight after."""
    for spec in farmer.media:
        media = Media(submission_id=submission.id, ref=spec.ref, kind=spec.kind, filename=spec.filename,
                      source=spec.source, required=spec.required)
        if spec.source == "url":
            media.source_url, media.source_url_redacted = spec.value, redact_url(spec.value)
        else:
            try:
                checked = check_file(decode_base64(spec.value), settings)
                media.blob, media.sha256, media.mime = checked.content, checked.sha256, checked.mime
                media.size, media.fetched_at = len(checked.content), utcnow()
            except MediaError as error:
                media.error = error.code.value
        session.add(media)


def receive(session: Session, *, index: int, batch_reference: str | None, record_id: str | None,
            payload: dict[str, Any], settings: Settings, today: date,
            kind: str = "farmer") -> RecordResult:
    """kind "update" comes from /mavuno/imports/update: it may match by national ID, and never creates."""
    update = kind == "update"
    clean_payload = redacted(payload)
    sha = payload_hash(clean_payload)
    farm_id = (payload.get("source_metadata") or {}).get("farm_id") if isinstance(
        payload.get("source_metadata"), dict) else None
    common: dict[str, Any] = {"index": index, "batch_reference": batch_reference, "record_id": record_id,
                              "farm_id": farm_id, "raw": clean_payload, "sha": sha, "kind": kind}
    try:
        record = FarmerRecord.model_validate(payload)
    except ValidationError as error:
        return _rejected(session, issues=_contract_issues(error), **common)

    # Only the latest counts: sending A, then B, then A again is a real change.
    duplicate = session.scalar(select(Intake).where(Intake.farm_id == farm_id, Intake.kind == kind,
                                                    Intake.status == "accepted")
                               .order_by(Intake.id.desc()).limit(1))
    if duplicate is not None and duplicate.payload_sha256 == sha:
        return RecordResult(index=index, record_id=record_id, status="queued", intake_id=duplicate.id,
                            duplicate=True, reason="duplicate")

    mapped = map_record(record, cached(session), settings, today)
    if mapped.report.issues:
        return _rejected(session, issues=mapped.report.issues, warnings=mapped.report.warnings, **common)
    issues, replaced = _resend_issues(session, mapped.farmers, update)
    if issues:
        return _rejected(session, issues=issues, warnings=mapped.report.warnings, **common)
    _supersede(session, replaced)
    session.flush()

    warnings = [issue.as_dict() for issue in mapped.report.warnings]
    intake = Intake(batch_reference=batch_reference, record_id=record_id, farm_id=farm_id, status="accepted",
                    kind=kind, raw_payload=clean_payload, payload_sha256=sha, warnings=warnings)
    session.add(intake)
    session.flush()
    head: Submission | None = None
    runnable: list[int] = []
    for farmer in mapped.farmers:
        if update:
            farmer.payload["mode"] = "update"
        state, depends_on = _dependency(session, farmer, head)
        submission = Submission(
            intake_id=intake.id, role=farmer.role, member_index=farmer.member_index,
            pula_id=farmer.pula_id, reference_id=farmer.reference_id, head_pula_id=farmer.head_pula_id,
            foundational_id=farmer.foundational_id,
            message_id=f"pula:{farm_id}:{farmer.role}:{farmer.member_index}:{sha[:12]}:{intake.id}",
            mapped_payload=farmer.payload, state=state.value, depends_on_submission_id=depends_on)
        session.add(submission)
        session.flush()
        session.add(Event(submission_id=submission.id, intake_id=intake.id, actor="api",
                          to_state=state.value))
        _store_media(session, submission, farmer, settings)
        if state == State.VALIDATED:
            runnable.append(submission.id)
        if farmer.role == "head":
            head = submission
    return RecordResult(index=index, record_id=record_id, status="queued", intake_id=intake.id,
                        warnings=warnings, submission_ids=runnable)


def receive_land(session: Session, *, index: int, batch_reference: str | None, record: LandUpdateRecord,
                 settings: Settings, today: date) -> RecordResult:
    raw = record.model_dump()
    clean_payload = redacted(raw)
    sha = payload_hash(clean_payload)
    common: dict[str, Any] = {"index": index, "batch_reference": batch_reference,
                              "record_id": record.record_id, "farm_id": record.farm_id,
                              "raw": clean_payload, "sha": sha, "kind": "land_update"}
    mapped = map_land_update(record, cached(session), settings, today)
    if mapped.report.issues:
        return _rejected(session, issues=mapped.report.issues, warnings=mapped.report.warnings, **common)
    farmer = mapped.farmers[0]
    warnings = [issue.as_dict() for issue in mapped.report.warnings]
    intake = Intake(batch_reference=batch_reference, record_id=record.record_id, farm_id=record.farm_id,
                    kind="land_update", status="accepted", raw_payload=clean_payload, payload_sha256=sha,
                    warnings=warnings)
    session.add(intake)
    session.flush()
    # A farmer still on its way to the register goes first.
    pending = session.scalar(select(Submission).where(Submission.pula_id == farmer.pula_id,
                                                      Submission.role != "land_update",
                                                      Submission.state.in_(ACTIVE_STATES)))
    state = State.WAITING_FOR_HEAD if pending else State.VALIDATED
    submission = Submission(
        intake_id=intake.id, role="land_update", member_index=0, pula_id=farmer.pula_id,
        message_id=f"pula:{farmer.pula_id}:land:{sha[:12]}:{intake.id}", mapped_payload=farmer.payload,
        state=state.value, depends_on_submission_id=pending.id if pending else None)
    session.add(submission)
    session.flush()
    session.add(Event(submission_id=submission.id, intake_id=intake.id, actor="api", to_state=state.value))
    _store_media(session, submission, farmer, settings)
    return RecordResult(index=index, record_id=record.record_id, status="queued", intake_id=intake.id,
                        warnings=warnings, submission_ids=[submission.id] if state == State.VALIDATED else [])
