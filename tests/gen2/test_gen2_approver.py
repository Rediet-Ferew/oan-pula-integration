"""The Pula approver, against the registry's real tables and a stand-in for AWE."""
import json

import httpx
import pytest
from sqlalchemy import select, text

from mavuno_import_api.gen2.approver import AweClient, AweError, review, run_reviews
from mavuno_import_api.gen2.config import Settings
from mavuno_import_api.gen2.db import ApproverReview, _session_maker, session_scope

GOOD = {"import_source": "PULA", "pula_id": "ET-1", "foundational_id": "111122223333", "rid": None,
        "geo_lowest_level_value_id": "ET08021918"}


@pytest.mark.parametrize(("change", "word"), [
    ({"import_source": "ODK"}, "not a Pula"), ({"pula_id": None}, "farm_id"),
    ({"foundational_id": None}, "national ID"), ({"geo_lowest_level_value_id": None}, "location"),
])
def test_review_leaves_what_it_cannot_vouch_for(change, word):
    outcome = review({**GOOD, **change}, [])
    assert outcome.approve is False and word in outcome.reason


def test_review_approves_a_clean_record_and_accepts_a_rid():
    assert review(GOOD, []).approve is True
    assert review({**GOOD, "foundational_id": None, "rid": "1" * 29}, []).approve is True


def test_review_leaves_a_held_national_id_and_a_missing_record():
    assert "FR-9" in review(GOOD, ["FR-9"]).reason
    assert review(None, []).approve is False


class FakeAwe:
    def __init__(self):
        self.tasks, self.decided, self.fail = [], [], False

    def handler(self, request):
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "t", "expires_in": 300})
        assert request.headers["authorization"] == "Bearer t"
        if request.method == "GET":
            return httpx.Response(200, json={"items": self.tasks})
        if self.fail:
            return httpx.Response(409, text="state conflict")
        self.decided.append((request.url.path.split("/")[-2], json.loads(request.content)))
        return httpx.Response(201, json={})


@pytest.fixture
def awe(database):
    fake = FakeAwe()
    settings = Settings(awe_url="http://awe", approver_token_url="http://kc/token",
                        approver_client_secret="s")
    client = AweClient(settings, httpx.Client(transport=httpx.MockTransport(fake.handler)))
    with session_scope() as session:
        session.execute(text("TRUNCATE pula_gen2.approver_review"))
    return fake, client


def intake(registry, submission_id, **values):
    row = {"submission_id": submission_id, "internal_record_id": submission_id[-8:], "created_by": "x",
           "last_approved_by": "x", "record_status": "ACTIVE", **GOOD, **values}
    names, binds = ", ".join(row), ", ".join(f":{key}" for key in row)
    with registry.engine.begin() as connection:
        statement = f"INSERT INTO g2p_intake_form_farmers ({names}, created_at, last_approved_at) "  # noqa: S608
        connection.execute(text(f"{statement}VALUES ({binds}, now(), now())"), row)


def task(task_id, submission_id, stage=1, kind="registry.intake_form"):
    return {"id": task_id, "artifact_id": submission_id, "artifact_type": kind, "stage_order": stage}


def run(awe, registry):
    with _session_maker()() as session:
        return run_reviews(session, awe[1], registry.engine)


S1, S2 = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002"


def test_a_clean_record_is_approved_at_each_stage(awe, registry):
    intake(registry, S1)
    awe[0].tasks = [task("t1", S1, 1)]
    assert run(awe, registry) == {"approved": 1, "left": 0}
    awe[0].tasks = [task("t2", S1, 2)]
    assert run(awe, registry) == {"approved": 1, "left": 0}
    assert [item[0] for item in awe[0].decided] == ["t1", "t2"]
    assert awe[0].decided[0][1]["action"] == "approve"


def test_a_duplicate_is_left_for_an_officer_and_never_rejected(awe, registry):
    intake(registry, S1)
    with registry.engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO g2p_register_farmers (internal_record_id, functional_record_id, foundational_id, "
            "created_by, created_at, last_approved_at, last_approved_by, record_status, "
            "authentication_expiry_notified) VALUES ('a', 'FR-9', '1111 2222 3333', 'x', now(), now(), 'x', "
            "'ACTIVE', false)"))
    awe[0].tasks = [task("t1", S1)]
    assert run(awe, registry) == {"approved": 0, "left": 1}
    assert awe[0].decided == []
    with session_scope() as session:
        row = session.scalars(select(ApproverReview)).one()
    assert row.decision == "left_for_officer" and "FR-9" in row.reason


def test_a_task_left_once_is_not_reviewed_again(awe, registry):
    awe[0].tasks = [task("t1", S1)]
    assert run(awe, registry) == {"approved": 0, "left": 1}
    assert run(awe, registry) == {"approved": 0, "left": 0}


def test_change_requests_are_left_to_officers(awe, registry):
    awe[0].tasks = [task("t1", S1, kind="registry.change_request")]
    assert run(awe, registry) == {"approved": 0, "left": 1}


def test_a_refused_decision_is_retried_next_time(awe, registry):
    intake(registry, S1)
    awe[0].tasks = [task("t1", S1)]
    awe[0].fail = True
    with pytest.raises(AweError):
        run(awe, registry)
    awe[0].fail = False
    assert run(awe, registry) == {"approved": 1, "left": 0}


def test_the_approver_is_off_unless_asked_for():
    assert Settings().approver_enabled is False
