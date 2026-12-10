"""The Pula approver: a service account that reviews AWE tasks and decides them.

It only approves. A record it can't vouch for is left open, and the officers on the
same stage decide it, so the approver can never turn a farmer away by itself. Each
stage is its own task, so a record passes through here twice.

The decision goes through AWE like any officer's, and the registry then creates the
farmer on its own path, with its history, FR- id, outgest and scores.
"""
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from .config import Settings
from .db import ApproverReview
from .normalise.text import digits

_logger = logging.getLogger("mavuno_import_api.gen2.approver")

INTAKE_ARTIFACT = "registry.intake_form"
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
        response = self.client.get(self.base_url, headers=self._headers(), timeout=30,
                                   params={"status": "open", "page_size": 100})
        if response.status_code != 200:
            raise AweError(f"task list answered {response.status_code}")
        return list(response.json().get("items") or [])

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


def run_reviews(session: Session, client: AweClient, engine: Engine) -> dict[str, int]:
    """Decide every open task this account holds. Tasks left for an officer aren't looked at again."""
    counts = {"approved": 0, "left": 0}
    tasks = client.open_tasks()
    seen = set(session.scalars(select(ApproverReview.task_id).where(
        ApproverReview.task_id.in_([task["id"] for task in tasks]))))
    for task in tasks:
        if task["id"] in seen:
            continue
        if task.get("artifact_type") == INTAKE_ARTIFACT:
            outcome = review(*_read_intake(engine, str(task.get("artifact_id"))))
        else:
            outcome = Review(False, f"{task.get('artifact_type')} is left to officers")
        if outcome.approve:
            client.approve(task["id"], outcome.reason)
        else:
            _logger.info("task %s left for an officer: %s", task["id"], outcome.reason)
        session.add(ApproverReview(task_id=task["id"], artifact_id=str(task.get("artifact_id")),
                                   artifact_type=str(task.get("artifact_type")),
                                   stage_order=task.get("stage_order"),
                                   decision="approved" if outcome.approve else "left_for_officer",
                                   reason=outcome.reason))
        session.commit()
        counts["approved" if outcome.approve else "left"] += 1
    return counts
