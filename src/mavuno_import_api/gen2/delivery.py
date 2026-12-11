"""Getting one prepared farmer into the registry: an intake form, or change requests.

Each step is written down as soon as it is done (`save`), outside any database transaction,
so a worker that dies part way is carried on by the next one rather than starting again.
"""
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .errors import Code
from .registry.changes import check_land_woredas, plan_update
from .registry.intake_form import IntakeForm, farmer_record_id, form_rows, only_missing
from .registry.register import HeadNotReady, Register, Skipped, WriteRefused, national_id
from .registry.staff_api import RegistryRefused, RegistryUnavailable, StaffApi

# The registry's words when another request on the same record and section is undecided.
_PENDING = ("pending change request already exists", "earlier pending change request")
DECIDED_AGAINST = ("REJECTED", "CANCELLED")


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
    # What is done so far: submission_id, documents {ref: id}, changes {section: {...}}.
    done: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Outcome:
    """What happened.

    sent: in the registry, waiting for approval. draft: in the registry, for staff to complete
    and submit. finished: nothing left to do. waiting: the
    head is not registered yet. skipped, refused: it ends here. retry: try again later.
    """

    kind: str
    detail: str | None = None
    code: Code | None = None
    operation: str | None = None
    internal_record_id: str | None = None
    functional_record_id: str | None = None
    household_internal_record_id: str | None = None


Save = Callable[[dict[str, Any]], None]


class Delivery:
    def __init__(self, api: StaffApi, register: Register, form: IntakeForm) -> None:
        self.api, self.register, self.form = api, register, form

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
        if job.done.get("submission_id"):  # started as a new farmer: it is carried on as one
            return self._register(job, save)
        fin, rid = national_id(job.payload)
        existing = self.register.find_farmer(job.pula_id, fin, rid)
        land_only, update_only = job.role == "land_update", job.payload.get("mode") == "update"
        if existing is None:
            if land_only or update_only:
                raise WriteRefused(Code.FARMER_NOT_FOUND,
                                   "No matching farmer found by farm_id or national_id.")
            return self._register(job, save)
        self.register.check_can_update(existing, job.pula_id, by_national_id=update_only)
        if land_only:
            check_land_woredas(existing, job.payload["sections"]["farmer_lands"])
        return self._update(job, save, existing)

    def _documents(self, job: Job, save: Save) -> dict[str, str]:
        documents: dict[str, str] = job.done.setdefault("documents", {})
        for file in job.files:
            if file.ref not in documents:
                documents[file.ref] = self.api.upload(file.filename, file.content, file.mime)
                save(job.done)
        return documents

    # A new farmer

    def _register(self, job: Job, save: Save) -> Outcome:
        submission_id, status = job.done.get("submission_id"), None
        if submission_id:
            status = self.register.draft_status(submission_id)
        else:
            # A worker that died before writing it down may have left a draft.
            found = self.register.find_submission(farmer_record_id(job.message_id))
            if found:
                submission_id, status = found
                self._note(job, save, submission_id=submission_id)
        if status and status != "DRAFT":
            return Outcome("sent", operation="created")
        head = job.payload.get("head_pula_id")
        household = self.register.household_of(str(head)) if head else None
        if not self.register.asks_consent():
            self._drop_consent(job)
        rows = form_rows(job.message_id, job.payload["sections"], self._documents(job, save), household,
                         children_on_land=self.register.children_on_land())
        try:
            submission_id = self.form.fill(submission_id if status else None, rows)
            self._note(job, save, submission_id=submission_id)
        except RegistryRefused:
            if self._submitted(job):
                return Outcome("sent", operation="created")
            self._discard(job, save)
            raise
        try:
            self.form.finalize(submission_id)
        except RegistryRefused as refused:
            if self._submitted(job):
                return Outcome("sent", operation="created")  # an earlier answer was lost on the way
            if only_missing(refused.message):
                # Answers Pula does not collect: staff fill them in and submit the form.
                return Outcome("draft", refused.message, Code.NEEDS_COMPLETION, "created")
            self._discard(job, save)
            raise
        return Outcome("sent", operation="created")

    @staticmethod
    def _drop_consent(job: Job) -> None:
        for row in job.payload["sections"].get("farmer_identity") or []:
            row.pop("consent_form", None)

    @staticmethod
    def _note(job: Job, save: Save, **values: Any) -> None:
        job.done.update(values)
        save(job.done)

    def _draft_of(self, job: Job) -> tuple[str, str] | None:
        """(submission id, draft status) as the registry has it now."""
        return self.register.find_submission(farmer_record_id(job.message_id))

    def _submitted(self, job: Job) -> bool:
        found = self._draft_of(job)
        return found is not None and found[1] != "DRAFT"

    def _discard(self, job: Job, save: Save) -> None:
        """Remove a draft the registry refused. Only ever a draft, and only our own."""
        found = self._draft_of(job)
        if found is None or found[1] != "DRAFT":
            return
        try:
            self.form.discard(found[0])
        except (RegistryRefused, RegistryUnavailable):
            return  # left for an officer to remove
        job.done.pop("submission_id", None)
        save(job.done)

    # A registered farmer

    def _update(self, job: Job, save: Save, existing: dict[str, Any]) -> Outcome:
        # An answer already in the register stays: a farmer who said no is never turned into a yes.
        if existing.get("consent_form") is not None or not self.register.asks_consent():
            self._drop_consent(job)
        changes: dict[str, dict[str, Any]] = job.done.setdefault("changes", {})
        self._refresh(changes)
        plan = plan_update(self.register, self.form.settings, message_id=job.message_id, existing=existing,
                           payload=job.payload, documents=self._documents(job, save))
        if plan.left_out:
            job.done["left_out"] = sorted(plan.left_out)
        held_up = plan.waiting
        for change in plan.changes:
            if change.key in changes:
                continue
            try:
                answer = self.api.call("/change-requests/create_change_request", {
                    "register_id": change.register_id, "tab_id": change.section.tab_id,
                    "section_id": change.section.section_id,
                    "section_register_id": change.section.section_register_id,
                    "internal_record_id": change.record_id, "change_payload": change.rows})
                changes[change.key] = {"id": str(answer["change_request_id"]), "status": "PENDING"}
            except RegistryRefused as refused:
                if any(words in refused.message.lower() for words in _PENDING):
                    ours = self._already_sent(change.record_id, change.section.section_id, change.rows)
                    if ours is None:
                        held_up = True  # someone else's: this section waits its turn
                        continue
                    changes[change.key] = {"id": ours, "status": "PENDING"}
                else:
                    # The other sections still go; this one is reported.
                    changes[change.key] = {"id": None, "status": "REFUSED", "reason": refused.message}
            save(job.done)
        return self._verdict(changes, existing, held_up)

    def _refresh(self, changes: dict[str, dict[str, Any]]) -> None:
        open_ids = [change["id"] for change in changes.values() if change["status"] == "PENDING"]
        statuses = self.register.change_request_status(open_ids)
        for change in changes.values():
            if change["status"] == "PENDING" and change["id"] in statuses:
                status, remarks = statuses[change["id"]]
                change.update({"status": status, **({"reason": remarks} if remarks else {})})

    def _already_sent(self, record: str, section_id: str, rows: list[dict[str, Any]]) -> str | None:
        """The undecided request a lost answer hid from us: it says exactly what this one does."""
        def comparable(payload: Any) -> str:
            stored = json.loads(payload) if isinstance(payload, str) else payload
            return json.dumps([{key: value for key, value in row.items() if value is not None}
                               for row in stored], sort_keys=True, default=str)
        wanted = comparable(rows)
        return next((request for request, payload in self.register.pending_change_requests(record, section_id)
                     if comparable(payload) == wanted), None)

    @staticmethod
    def _verdict(changes: dict[str, dict[str, Any]], existing: dict[str, Any], held_up: bool) -> Outcome:
        pending = [key for key, change in changes.items() if change["status"] == "PENDING"]
        against = {key: change for key, change in changes.items() if change["status"] in DECIDED_AGAINST}
        refused = {key: change for key, change in changes.items() if change["status"] == "REFUSED"}
        record = {"operation": "updated", "internal_record_id": str(existing["internal_record_id"]),
                  "functional_record_id": existing.get("functional_record_id"),
                  "household_internal_record_id": existing.get("link_internal_record_id")}
        if pending:
            return Outcome("sent", None, **record)
        if against or refused:
            # With a section turned down, what was waiting on it may never come: it ends here.
            detail = "; ".join(f"{key}: {change.get('reason') or change['status']}"
                               for key, change in {**against, **refused}.items())
            applied = sorted(key for key, change in changes.items() if change["status"] == "APPROVED")
            if applied:
                detail += f" (applied: {', '.join(applied)})"
            return Outcome("refused", detail,
                           Code.REVIEWER_REJECTED if against else Code.REGISTRY_REJECTED, **record)
        return Outcome("sent" if held_up else "finished", None, **record)
