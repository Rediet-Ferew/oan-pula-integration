"""Failures for Pula and ATI (replaces the failed_* CSV reports)."""
import csv
import io
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import Intake, Submission
from ..states import State

FAILED_STATES = (State.REJECTED, State.REJECTED_BY_REVIEWER, State.DEAD)
COLUMNS = ["intake_id", "record_id", "farm_id", "pula_id", "role", "state", "error_code", "error_detail",
           "received_at", "updated_at"]


def failures(session: Session, since: datetime | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    rejected = select(Intake).where(Intake.status == "rejected")
    failed = (select(Submission, Intake).join(Intake, Submission.intake_id == Intake.id)
              .where(Submission.state.in_(FAILED_STATES)))
    if since is not None:
        rejected = rejected.where(Intake.received_at >= since)
        failed = failed.where(Submission.updated_at >= since)
    for intake in session.scalars(rejected.order_by(Intake.id)):
        for issue in intake.errors:
            rows.append({"intake_id": intake.id, "record_id": intake.record_id, "farm_id": intake.farm_id,
                         "pula_id": intake.farm_id, "role": None, "state": "rejected",
                         "error_code": issue["code"], "error_detail": f"{issue['field']}: {issue['message']}",
                         "received_at": intake.received_at.isoformat(), "updated_at": None})
    for submission, intake in session.execute(failed.order_by(Submission.id)):
        rows.append({"intake_id": intake.id, "record_id": intake.record_id, "farm_id": intake.farm_id,
                     "pula_id": submission.pula_id, "role": submission.role, "state": submission.state,
                     "error_code": submission.error_code, "error_detail": submission.error_detail,
                     "received_at": intake.received_at.isoformat(),
                     "updated_at": submission.updated_at.isoformat()})
    return rows


def as_csv(rows: list[dict[str, Any]]) -> str:
    output = io.StringIO()
    writer = csv.DictWriter(output, COLUMNS)
    writer.writeheader()
    for row in rows:
        # A leading = + - or @ would run as a formula when the file is opened in a spreadsheet.
        writer.writerow({key: f"'{value}" if isinstance(value, str) and value[:1] in "=+-@" else value
                         for key, value in row.items()})
    return output.getvalue()
