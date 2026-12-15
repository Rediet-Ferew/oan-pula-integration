"""Getting one prepared farmer into the registry through its Partner API.

A new farmer is one signed DCI message (PULA_TO_FARMER_INTAKE). An update is one message per
section that changes, on the same data model: the registry makes each a change request for a
registered farmer, named by its functional_record_id, or writes it on the form of a farmer still
waiting for approval, named by its Mavuno id and national ID. Either is done at once, and the
answer says which. Contract: farmer-registry
docs/pula-intake.md.

Each step is written down as soon as it is done (`save`), outside any database transaction,
so a worker that dies part way is carried on by the next one rather than starting again.
"""
import base64
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .errors import Code
from .registry.changes import MEMBERS_SECTION, check_land_woredas, plan_update
from .registry.partner_api import PartnerApi
from .registry.records import resolved
from .registry.register import HeadNotReady, Register, Skipped, WriteRefused, national_id
from .registry.staff_api import RegistryRefused, RegistryUnavailable

# The registry's words when another request on the same record and section is undecided.
_PENDING = ("change request pending", "pending change request already exists", "earlier pending change request")
DECIDED_AGAINST = ("REJECTED", "CANCELLED")
# The Partner API's answer for an update written on a form (farmer-registry nrlais_ingest.py).
INTAKE_FORM_PREFIX = "intake-form:"
# A section's message: PENDING, its change request (the answer's correlation id) waiting for a
# decision, then that decision; APPLIED, written on the farmer's form (the answer is
# INTAKE_FORM_PREFIX + its submission id); WAITING behind another undecided request on the same
# section, sent again under a new id once that is decided; REFUSED, with the registry's reason.
IN_FLIGHT = ("PENDING",)
DONE = ("APPROVED", "APPLIED")


@dataclass(frozen=True)
class FileToStore:
    ref: str
    content: bytes
    mime: str
    filename: str


@dataclass
class Job:
    """A submission row, read out so nothing is held while the registry is called."""

    message_id: str
    pula_id: str
    role: str
    payload: dict[str, Any]
    files: list[FileToStore] = field(default_factory=list)
    # Progress: correlation_id, submission_id, documents {ref: id}, changes {section: {...}}.
    done: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Outcome:
    """What happened.

    sent: in the registry. finished: nothing left to do. waiting: the head is not registered
    yet. skipped, refused: it ends here. retry: try again later.
    """

    kind: str
    detail: str | None = None
    code: Code | None = None
    operation: str | None = None
    internal_record_id: str | None = None
    functional_record_id: str | None = None
    household_internal_record_id: str | None = None


Save = Callable[[dict[str, Any]], None]


def files_of(job: Job) -> dict[str, Any]:
    """What stands for each file in a row: the registry's id of one it holds, else the file itself."""
    files: dict[str, Any] = {file.ref: {
        "__type": "File", "name": file.filename, "type": file.mime,
        "data": base64.b64encode(file.content).decode()} for file in job.files}
    files.update(job.done.get("documents") or {})
    return files


def record_of(job: Job, household: str | None = None) -> dict[str, Any]:
    """The record the registry's enricher takes; a member names its head's household id."""
    files = files_of(job)
    sections = {name: kept for name, rows in job.payload["sections"].items()
                if (kept := [row for source in rows if (row := resolved(source, files))])}
    record: dict[str, Any] = {"pula_id": job.pula_id, "sections": sections}
    if household:
        record["head_household_id"] = household
    return record


def update_of(job: Job, existing: dict[str, Any], section: str, rows: list[dict[str, Any]],
              on_form: bool) -> dict[str, Any]:
    """One section's update. A registered farmer is named by its functional_record_id; one on a
    form, which has none yet, by its Mavuno id and national ID."""
    record: dict[str, Any] = {"import_source": "PULA", "section": section, "sections": {section: rows}}
    if on_form:
        fin, rid = national_id(job.payload)
        record.update({"pula_id": job.pula_id, **({"foundational_id": fin} if fin else {}),
                       **({"rid": rid} if rid else {})})
    else:
        record["functional_record_id"] = existing["functional_record_id"]
    return record


def message_id_of(job: Job, section: str, attempt: int) -> str:
    return f"{job.message_id}:{section}" + (f":{attempt}" if attempt > 1 else "")


def _pending_elsewhere(reason: str) -> bool:
    return any(words in reason.lower() for words in _PENDING)


def _changed_record(existing: dict[str, Any], section: str) -> tuple[str, str]:
    """(record, section id) a registered farmer's section changes: the household's, or its own."""
    if section in ("household_information", "hh_members"):
        return str(existing.get("link_internal_record_id")), MEMBERS_SECTION if section == "hh_members" else section
    return str(existing["internal_record_id"]), section


class Delivery:
    def __init__(self, partner: PartnerApi, register: Register, settings: Settings) -> None:
        self.partner, self.register, self.settings = partner, register, settings

    def run(self, job: Job, save: Save) -> Outcome:
        """Send a farmer, or carry on with one. Safe to run again at any point."""
        try:
            return self._run(job, save)
        except HeadNotReady:
            return Outcome("waiting")
        except Skipped as skipped:
            return Outcome("skipped", skipped.reason)
        except WriteRefused as refused:
            return Outcome("refused", refused.detail, refused.code)
        except RegistryRefused as refused:
            return Outcome("refused", refused.message, Code.REGISTRY_REJECTED)
        except RegistryUnavailable as error:
            return Outcome("retry", str(error)[:300], Code.TRANSIENT)

    def _run(self, job: Job, save: Save) -> Outcome:
        if job.done.get("submission_id") or job.done.get("correlation_id"):
            return Outcome("sent", operation="created")  # only its answer is awaited
        fin, rid = national_id(job.payload)
        land_only, update_only = job.role == "land_update", job.payload.get("mode") == "update"
        existing = self.register.find_farmer(job.pula_id, fin, rid)
        on_form = existing is None and (existing := self.register.find_form_farmer(job.pula_id, fin, rid)) is not None
        if on_form and not (land_only or update_only) and \
                self.register.received(self.settings.sender_id, job.message_id):
            # Its own form: the answer to its message was lost. Sent again, it gets that answer.
            return self._register(job, save)
        if existing is None:
            if land_only or update_only:
                raise WriteRefused(Code.FARMER_NOT_FOUND,
                                   "No matching farmer found by farm_id or national_id.")
            return self._register(job, save)
        self.register.check_can_update(existing, job.pula_id, by_national_id=update_only)
        if on_form and existing["form_approval_status"] != "PENDING":
            # Approved: on its way into the register, where it is changed by change request.
            return Outcome("retry", "the farmer's form was just approved; waiting for the register",
                           Code.TRANSIENT)
        if land_only:
            check_land_woredas(existing, job.payload["sections"]["farmer_lands"])
        return self._update(job, save, existing, str(existing["submission_id"]) if on_form else None)

    # A new farmer

    def _register(self, job: Job, save: Save) -> Outcome:
        head = job.payload.get("head_pula_id")
        # Raises HeadNotReady until the head is registered.
        household = self.register.household_of(str(head)) if head else None
        if not self.register.asks_consent():
            self._drop_consent(job)
        job.done["correlation_id"] = self.partner.send(record_of(job, household), job.message_id)
        save(job.done)
        return Outcome("sent", operation="created")

    @staticmethod
    def _drop_consent(job: Job) -> None:
        for row in job.payload["sections"].get("farmer_identity") or []:
            row.pop("consent_form", None)

    # A farmer already in the registry: registered, or on a form

    def _update(self, job: Job, save: Save, existing: dict[str, Any], form: str | None) -> Outcome:
        # An answer already held stays: a farmer who said no is never turned into a yes.
        if existing.get("consent_form") is not None or not self.register.asks_consent():
            self._drop_consent(job)
        changes: dict[str, dict[str, Any]] = job.done.setdefault("changes", {})
        self._refresh(changes)
        plan = plan_update(self.register, self.settings, existing=existing, payload=job.payload,
                           documents=files_of(job), form=form)
        if plan.left_out:
            job.done["left_out"] = sorted(plan.left_out)
        planned = {change.section for change in plan.changes}
        for section in [key for key, change in changes.items() if change["status"] == "WAITING"]:
            if section not in planned:
                del changes[section]  # what it would have changed is already so
        for change in plan.changes:
            entry = changes.get(change.section)
            if entry and entry["status"] != "WAITING":
                continue
            if entry and self.register.has_pending_change_request(*_changed_record(existing, change.section)):
                continue  # still behind another request: sent again once that is decided
            attempt = (entry or {}).get("attempt", 0) + 1
            message_id = message_id_of(job, change.section, attempt)
            sent = {"id": None, "message_id": message_id, "attempt": attempt}
            try:
                answer = self.partner.send(update_of(job, existing, change.section, change.rows, form is not None),
                                           message_id, update=True)
            except RegistryRefused as refused:
                status = "WAITING" if _pending_elsewhere(refused.message) else "REFUSED"
                changes[change.section] = {**sent, "status": status, "reason": refused.message}
            else:
                if answer.startswith(INTAKE_FORM_PREFIX):
                    changes[change.section] = {**sent, "status": "APPLIED",
                                               "submission_id": answer.removeprefix(INTAKE_FORM_PREFIX)}
                else:
                    changes[change.section] = {**sent, "id": answer, "status": "PENDING"}
            save(job.done)
        outcome = self._verdict(changes, None if form else existing)
        if outcome.kind == "finished" and form is None:
            self._keep_documents(job, str(existing["internal_record_id"]))
        return outcome

    def _refresh(self, changes: dict[str, dict[str, Any]]) -> None:
        """The decisions on the change requests sent."""
        open_ids = [change["id"] for change in changes.values() if change["status"] == "PENDING"]
        statuses = self.register.change_request_status(open_ids)
        for change in changes.values():
            if change["status"] == "PENDING" and change["id"] in statuses:
                status, remarks = statuses[change["id"]]
                change.update({"status": status, **({"reason": remarks} if remarks else {})})

    def _keep_documents(self, job: Job, farmer_id: str) -> None:
        """The ids the registry gave the files sent, so the same file sent again is no change."""
        sent = {file.ref for file in job.files}
        held = self.register.documents(farmer_id, job.payload["sections"])
        job.done.setdefault("documents", {}).update({ref: held[ref] for ref in sent & held.keys()})

    @staticmethod
    def _verdict(changes: dict[str, dict[str, Any]], registered: dict[str, Any] | None) -> Outcome:
        """How the update stands; `registered`: the farmer's register row, None for one on a form."""
        open_ = [key for key, change in changes.items() if change["status"] in IN_FLIGHT + ("WAITING",)]
        against = {key: change for key, change in changes.items() if change["status"] in DECIDED_AGAINST}
        refused = {key: change for key, change in changes.items() if change["status"] == "REFUSED"}
        record: dict[str, Any] = {"operation": "updated"}
        if registered is not None:
            record.update({"internal_record_id": str(registered["internal_record_id"]),
                           "functional_record_id": registered.get("functional_record_id"),
                           "household_internal_record_id": registered.get("link_internal_record_id")})
        if open_:
            return Outcome("sent", None, **record)
        if against or refused:
            # With a section turned down, the update is not what Pula sent: it ends here.
            detail = "; ".join(f"{key}: {change.get('reason') or change['status']}"
                               for key, change in {**against, **refused}.items())
            applied = sorted(key for key, change in changes.items() if change["status"] in DONE)
            if applied:
                detail += f" (applied: {', '.join(applied)})"
            return Outcome("refused", detail,
                           Code.REVIEWER_REJECTED if against else Code.REGISTRY_REJECTED, **record)
        return Outcome("finished", None, **record)
