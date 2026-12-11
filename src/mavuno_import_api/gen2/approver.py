"""The Pula approver: a service account that reviews AWE tasks and decides them.

It decides only what this service sent: new farmers and updates. It only approves. A record it can't vouch for is left open, and the officers on the
same stage decide it, so the approver can never turn a farmer away by itself. Each
stage is its own task, so a record passes through here twice.

The decision goes through AWE like any officer's, and the registry then creates the
farmer on its own path, with its history, FR- id, outgest and scores.
"""
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from .config import Settings
from .db import ApproverReview, Submission
from .normalise.text import digits
from .states import TRACK_STATES

_logger = logging.getLogger("mavuno_import_api.gen2.approver")

INTAKE_ARTIFACT = "registry.intake_form"
CHANGE_ARTIFACT = "registry.change_request"
# A change to who the farmer is needs a person.
IDENTITY_FIELDS = frozenset({"foundational_id", "rid", "has_national_id", "pula_id"})
PAGE_SIZE = 100  # the most AWE gives at once
APPROVE_COMMENT = "Pula approver: checks passed"


class AweError(Exception):
    pass


@dataclass(frozen=True)
class Review:
    approve: bool
    reason: str


def review(record: dict[str, Any] | None, holders: list[str]) -> Review:
    """Whether the approver can vouch for a farmer's intake. No I/O."""
    if record is None:
        return Review(False, "no farmer on this submission")
    if str(record.get("import_source") or "").upper() != "PULA":
        return Review(False, "not a Pula record")
    if not record.get("pula_id"):
        return Review(False, "no farm_id")
    if not record.get("foundational_id") and not record.get("rid"):
        return Review(False, "no national ID")
    if not record.get("geo_lowest_level_value_id"):
        return Review(False, "no location")
    if holders:
        return Review(False, f"national ID is already registered to {holders[0]}")
    return Review(True, APPROVE_COMMENT)


def review_change(rows: list[dict[str, Any]] | None) -> Review:
    """Whether the approver can vouch for an update. No I/O."""
    if not rows:
        return Review(False, "nothing on this change request")
    # An empty value never clears a field, so it changes nothing.
    identity = sorted({key for row in rows for key in IDENTITY_FIELDS & row.keys()
                       if row[key] is not None})
    if identity:
        return Review(False, f"changes who the farmer is: {', '.join(identity)}")
    return Review(True, APPROVE_COMMENT)


class AweClient:
    def __init__(self, settings: Settings, client: httpx.Client) -> None:
        self.base_url = settings.awe_url.rstrip("/") + "/v1/awe/tasks"
        self.settings, self.client = settings, client
        self._token: str | None = None
        self._expires_at = 0.0

    def _headers(self) -> dict[str, str]:
        if self._token is None or time.monotonic() >= self._expires_at:
            settings = self.settings
            response = self.client.post(settings.approver_token_url, timeout=30, data={
                "grant_type": "client_credentials", "client_id": settings.approver_client_id,
                "client_secret": settings.approver_client_secret.get_secret_value()})
            if response.status_code != 200:
                raise AweError(f"token request answered {response.status_code}")
            body = response.json()
            self._token = body["access_token"]
            self._expires_at = time.monotonic() + max(int(body.get("expires_in", 60)) - 30, 0)
        return {"Authorization": f"Bearer {self._token}"}

    def open_tasks(self) -> list[dict[str, Any]]:
        """Every open task this account holds, read before any is decided: deciding moves the pages."""
        tasks: dict[str, dict[str, Any]] = {}
        page = pages = 1
        while page <= pages:
            response = self.client.get(self.base_url, headers=self._headers(), timeout=30,
                                       params={"status": "open", "page": page, "page_size": PAGE_SIZE})
            if response.status_code != 200:
                raise AweError(f"task list answered {response.status_code}")
            body = response.json()
            tasks.update((task["id"], task) for task in body.get("items") or [])
            page, pages = page + 1, int(body.get("pages") or 1)
        return list(tasks.values())

    def approve(self, task_id: str, comment: str) -> None:
        response = self.client.post(f"{self.base_url}/{task_id}/decision", headers=self._headers(),
                                    timeout=30, json={"action": "approve", "comment": comment})
        if response.status_code != 201:
            raise AweError(f"decision answered {response.status_code}: {response.text[:200]}")


def _read_intake(engine: Engine, submission_id: str) -> tuple[dict[str, Any] | None, list[str]]:
    """The farmer on a submission, and who already holds its national ID."""
    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT import_source, pula_id, foundational_id, rid, geo_lowest_level_value_id "
            "FROM g2p_intake_form_farmers WHERE submission_id = :id LIMIT 1"),
            {"id": submission_id}).mappings().first()
        if row is None:
            return None, []
        fin = digits(row["foundational_id"])
        holders = list(connection.execute(text(
            "SELECT functional_record_id FROM g2p_register_farmers "
            "WHERE replace(foundational_id, ' ', '') = :fin AND record_status <> 'ARCHIVED'"),
            {"fin": fin}).scalars()) if fin else []
    return dict(row), holders


def _read_change(engine: Engine, change_request_id: str) -> list[dict[str, Any]] | None:
    """The rows a change request would write."""
    with engine.connect() as connection:
        payload = connection.scalar(text(
            "SELECT change_payload FROM g2p_register_change_request_payloads WHERE change_request_id = :id"),
            {"id": change_request_id})
    return json.loads(payload) if isinstance(payload, str) else payload


def sent_by_us(session: Session) -> set[tuple[str, str]]:
    """(artifact type, id) of everything this service sent that still waits for a decision."""
    waiting = [state.value for state in TRACK_STATES]
    forms = session.scalars(select(Submission.delivery["submission_id"].astext).where(
        Submission.state.in_(waiting), Submission.delivery.has_key("submission_id")))
    changes = session.scalars(text(
        "SELECT change.value ->> 'id' FROM pula_gen2.submission s, "
        "jsonb_each(s.delivery -> 'changes') change "
        "WHERE s.state = ANY(:states) AND change.value ->> 'id' IS NOT NULL"), {"states": waiting})
    return {(INTAKE_ARTIFACT, id) for id in forms} | {(CHANGE_ARTIFACT, id) for id in changes}


def run_reviews(session: Session, client: AweClient, engine: Engine) -> dict[str, int]:
    """Decide the open tasks on what this service sent.

    A task on anything else is passed over without a note: it is either an officer's, or ours
    and not written down yet, and then the next run finds it. One left for an officer is noted
    and not looked at again. One AWE refuses to take is tried again next time.
    """
    counts = {"approved": 0, "left": 0}
    tasks = client.open_tasks()
    ours = sent_by_us(session)
    tasks = [task for task in tasks if (task.get("artifact_type"), str(task.get("artifact_id"))) in ours]
    seen = set(session.scalars(select(ApproverReview.task_id).where(
        ApproverReview.task_id.in_([task["id"] for task in tasks]))))
    for task in tasks:
        if task["id"] in seen:
            continue
        artifact = str(task["artifact_id"])
        if task["artifact_type"] == INTAKE_ARTIFACT:
            outcome = review(*_read_intake(engine, artifact))
        else:
            outcome = review_change(_read_change(engine, artifact))
        if outcome.approve:
            try:
                client.approve(task["id"], outcome.reason)
            except AweError as error:
                # An officer may have got there first. It must not hold up the others.
                _logger.warning("task %s not approved: %s", task["id"], error)
                continue
        else:
            _logger.info("task %s left for an officer: %s", task["id"], outcome.reason)
        session.add(ApproverReview(task_id=task["id"], artifact_id=artifact,
                                   artifact_type=task["artifact_type"],
                                   stage_order=task.get("stage_order"),
                                   decision="approved" if outcome.approve else "left_for_officer",
                                   reason=outcome.reason))
        session.commit()
        counts["approved" if outcome.approve else "left"] += 1
    return counts
