"""A record from Pula to the register: signed DCI messages for new farmers, and one per section for updates."""
import base64

import httpx
import pytest
from gen2_records import INLINE_CERTIFICATE, PDF, URL, record, single
from gen2_registry import FARMER
from sqlalchemy import select

from mavuno_import_api.gen2 import worker
from mavuno_import_api.gen2.db import FarmerMap, Intake, Media, Submission, session_scope
from mavuno_import_api.gen2.queue.jobs import due
from mavuno_import_api.gen2.states import RUNNABLE_STATES

ADMIN = {"X-Admin-Api-Key": "admin-key"}


def send(api, path, body):
    response = api.post(f"/mavuno/imports/{path}", json=body)
    assert response.status_code == 200, response.text
    return response.json()["chunks"][0]["results"]


def post(api, *payloads, path="batch"):
    return send(api, path, {"batch_reference": "b1", "records": [
        {"record_id": f"r{i}", "payload": payload} for i, payload in enumerate(payloads)]})


def post_land(api, farm_id="ET-0002-1", fin="444455556666", **land):
    return send(api, "land-information", {"records": [{
        "record_id": "l", "farm_id": farm_id, "national_id": {"type": "uid", "value": fin},
        "land_information": [{"land_id": "LAND-2", "ownership_type": "tenant", "total_land_area": 0.75,
                              "kebele_code": "70203888013", **land}]}]})


def drain(context, rounds=3):
    """What the worker and the periodic dispatch do."""
    for _ in range(rounds):
        with session_scope() as session:
            worker.sweep_waiting(session, context)
            ids = due(session, RUNNABLE_STATES, 100)
        for submission_id in ids:
            worker.process(submission_id, context)


def get(pula_id):
    with session_scope() as session:
        return session.scalars(select(Submission).where(Submission.pula_id == pula_id)
                               .order_by(Submission.id.desc())).first()


def farmer_of(registry, pula_id):
    return registry.rows("g2p_register_farmers", pula_id=pula_id)[0]


def register(api, context, registry, payload=None):
    """A farmer, all the way to the register."""
    post(api, payload or single())
    drain(context)
    assert registry.approve_forms() == 1
    drain(context)
    assert get("ET-0002-1").state == "registered"


def sections_of(registry, name="create_change_request"):
    return [payload["section_id"] for call, payload in registry.calls if call == name]


def changed(**land):
    payload = single()
    payload["farmer"]["production"]["land_information"][0].update(land)
    return payload


# New farmers


def test_a_new_farmer_waits_for_approval_then_registers(api, context, registry):
    result = post(api, single())[0]
    assert result["status"] == "queued"
    drain(context)
    assert get("ET-0002-1").state == "pending_approval"
    assert registry.rows("g2p_register_farmers") == []  # nothing reaches the register unapproved
    registry.approve_forms()
    drain(context)
    row = get("ET-0002-1")
    assert (row.state, row.operation) == ("registered", "created")
    assert row.functional_record_id.startswith("FR-")
    status = api.get(f"/mavuno/imports/{result['intake_id']}").json()
    assert [item["state"] for item in status["submissions"]] == ["registered"]


def test_the_whole_form_survives_to_the_register(api, context, registry):
    register(api, context, registry)
    farmer = farmer_of(registry, "ET-0002-1")
    assert farmer["first_name"] == "Abebe" and farmer["is_household_head"] is True
    assert farmer["farming_type"] and farmer["geo_lowest_level_value_id"] == "ET08021918"
    assert (farmer["import_source"], farmer["enumerator_name"]) == ("PULA", "Test Enumerator")
    household = registry.rows("g2p_register_households")[0]
    assert farmer["link_internal_record_id"] == household["internal_record_id"]
    assert len(registry.rows("g2p_register_farmer_phones")) == 2
    member = registry.rows("g2p_register_household_members")[0]
    assert member["link_internal_record_id"] == household["internal_record_id"]
    land = registry.rows("g2p_register_lands")[0]
    assert land["link_internal_record_id"] == farmer["internal_record_id"]
    for table in ("crops", "livestocks", "farm_inputs"):
        assert len(registry.rows(f"g2p_register_{table}")) == 1, table


def test_a_new_farmer_is_one_dci_record(api, context, registry):
    """The stand-in checks the signature and the envelope (gen2_registry._ingest)."""
    register(api, context, registry)
    assert [name for name, _ in registry.calls] == ["ingest_data"]  # nothing through the Staff API
    record = registry.calls[0][1]
    assert set(record) == {"pula_id", "sections"} and record["pula_id"] == "ET-0002-1"
    land = record["sections"]["farmer_lands"][0]
    assert land["certificate_storage_id"]["__type"] == "File" and land["land_ref"]
    assert record["sections"]["farmer_crops_intake"][0]["link_land_ref"] == land["land_ref"]


def test_nothing_internal_is_sent(api, context, registry):
    register(api, context, registry)
    sent = str([payload for _, payload in registry.calls])
    for word in ("__media_ref", "__woreda_id"):
        assert word not in sent


def test_a_household_registers_head_first(api, context, registry):
    registry.media["/cert-1.pdf"] = httpx.Response(200, content=PDF)
    post(api, record())
    drain(context)
    assert (get("ET-0001-1").state, get("ET-0001-1-w").state) == ("pending_approval", "waiting_for_head")
    registry.approve_forms()
    drain(context)
    assert (get("ET-0001-1").state, get("ET-0001-1-w").state) == ("registered", "pending_approval")
    registry.approve_forms()
    drain(context)
    assert get("ET-0001-1-w").state == "registered"
    head, wife = farmer_of(registry, "ET-0001-1"), farmer_of(registry, "ET-0001-1-w")
    assert wife["link_internal_record_id"] == head["link_internal_record_id"]
    assert len(registry.rows("g2p_register_households")) == 1
    with session_scope() as session:
        assert session.get(FarmerMap, "ET-0001-1").is_head is True


def test_files_travel_in_the_message(api, context, registry):
    registry.media["/photo.jpg"] = httpx.Response(200, content=b"\xff\xd8\xff\xe0 synthetic")
    payload = single()
    payload["survey_images"] = [{"label": "farmer_photo",
                                 "url": "https://pula-media.s3.amazonaws.com/photo.jpg?sig=1"}]
    register(api, context, registry, payload)
    land, farmer = registry.rows("g2p_register_lands")[0], farmer_of(registry, "ET-0002-1")
    assert registry.documents[land["certificate_storage_id"]] == PDF
    assert registry.documents[farmer["record_image_document_id"]].startswith(b"\xff\xd8\xff")


def test_a_refused_form_is_reported_and_leaves_no_draft(api, context, registry):
    registry.refuse["ingest_data"] = "Fayda ID is already registered"
    post(api, single())
    drain(context)
    row = get("ET-0002-1")
    assert (row.state, row.error_code) == ("rejected", "registry_rejected")
    assert "already registered" in row.error_detail
    assert registry.forms == {}
    assert api.get("/mavuno/imports/failures").json()[0]["error_code"] == "registry_rejected"


LACKS = ("Cooperative and cluster membership: Member of a primary cooperative is required. Open "
         "Cooperative and cluster membership, fill it in and save, then submit again.; Documents: Identity "
         "document is required. Open Documents, add the file and save, then submit again.")


def test_a_form_lacking_answers_is_left_as_a_draft_for_staff(api, context, registry):
    registry.lacks = LACKS
    result = post(api, single())[0]
    drain(context)
    row = get("ET-0002-1")
    assert (row.state, row.error_code) == ("held_as_draft", "needs_completion")
    assert "primary cooperative" in row.error_detail and len(registry.forms) == 1
    calls = len(registry.calls)
    drain(context)
    assert len(registry.calls) == calls  # followed, and never sent again
    status = api.get(f"/mavuno/imports/{result['intake_id']}").json()
    assert status["submissions"][0]["state"] == "held_as_draft"
    registry._form(next(iter(registry.forms)), draft_status="FINAL")  # staff
    drain(context)
    row = get("ET-0002-1")
    assert (row.state, row.error_code) == ("pending_approval", None)
    registry.approve_forms()
    drain(context)
    assert get("ET-0002-1").state == "registered"


def test_a_household_waits_for_its_heads_draft(api, context, registry):
    from datetime import timedelta
    registry.media["/cert-1.pdf"] = httpx.Response(200, content=PDF)
    registry.lacks = LACKS
    post(api, record())
    drain(context)
    with session_scope() as session:
        for row in session.scalars(select(Submission)):
            row.created_at -= timedelta(days=30)
    drain(context)
    assert (get("ET-0001-1").state, get("ET-0001-1-w").state) == ("held_as_draft", "waiting_for_head")


def test_a_draft_staff_delete_ends_the_record(api, context, registry):
    registry.lacks = LACKS
    post(api, single())
    drain(context)
    with registry.engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM g2p_intake_form_submissions")
    drain(context)
    assert get("ET-0002-1").state == "rejected"


def test_a_message_the_registry_cannot_process_is_rejected(api, context, registry):
    registry.fails = "ING-ERR-004"
    registry.media["/cert-1.pdf"] = httpx.Response(200, content=PDF)
    post(api, record())
    drain(context)
    row = get("ET-0001-1")
    assert (row.state, row.error_code) == ("rejected", "registry_rejected") and "ING-ERR-004" in row.error_detail
    assert get("ET-0001-1-w").error_code == "head_not_registered"


def test_a_reviewers_rejection_fails_the_household(api, context, registry):
    registry.media["/cert-1.pdf"] = httpx.Response(200, content=PDF)
    post(api, record())
    drain(context)
    registry.reject_forms("photo does not match")
    drain(context)
    head = get("ET-0001-1")
    assert head.state == "rejected_by_reviewer" and "photo" in head.error_detail
    assert get("ET-0001-1-w").error_code == "head_not_registered"


def test_a_form_deleted_in_the_registry_ends_the_record(api, context, registry):
    post(api, single())
    drain(context)
    with registry.engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM g2p_intake_form_submissions")
    drain(context)
    assert get("ET-0002-1").state == "rejected"


def test_a_resend_waits_while_the_registry_decides(api, context, registry):
    post(api, single())
    drain(context)
    assert post(api, changed(total_land_area=3.0))[0]["reason"] == "in_registry_review"


# Trouble on the way


def test_a_lost_answer_never_submits_a_farmer_twice(api, context, registry):
    registry.lose_answer_of = "ingest_data"
    post(api, single())
    drain(context)
    assert get("ET-0002-1").state == "pending_approval"
    assert len(registry.rows("g2p_intake_form_submissions")) == 1
    assert len(registry.waiting_forms()) == 1


def test_a_worker_that_dies_carries_on_with_its_draft(api, context, registry, monkeypatch):
    post(api, single())
    monkeypatch.setattr(worker, "apply", lambda *args: 1 / 0)
    drain(context, 1)
    monkeypatch.undo()
    drain(context)
    assert get("ET-0002-1").state == "pending_approval"
    assert len(registry.rows("g2p_intake_form_submissions")) == 1


def test_an_outage_retries_then_gives_up_and_can_be_requeued(api, context, registry):
    registry.down = True
    post(api, single())
    drain(context, 1)
    assert get("ET-0002-1").state == "write_failed"
    drain(context, 4)
    row = get("ET-0002-1")
    assert (row.state, row.error_code) == ("dead", "transient")
    registry.down = False
    assert api.post(f"/admin/submissions/{row.id}/requeue", headers=ADMIN).status_code == 200
    drain(context)
    assert get("ET-0002-1").state == "pending_approval"


def test_an_expired_token_is_renewed(api, context, registry):
    register(api, context, registry)
    post(api, changed(total_land_area=2.5))
    registry.reject_token = True
    drain(context, 1)
    assert get("ET-0002-1").state == "pending_approval"


def test_a_cancelled_row_is_never_sent(api, context, registry):
    post(api, single())
    row = get("ET-0002-1")
    assert api.post(f"/admin/submissions/{row.id}/cancel", headers=ADMIN).status_code == 200
    worker.process(row.id, context)  # a stale message still in Redis
    assert registry.calls == [] and get("ET-0002-1").state == "cancelled"


def test_the_start_up_check_names_what_is_missing():
    from mavuno_import_api.gen2.config import Settings, missing_settings
    missing = missing_settings(Settings(token_url="", signing_kid=""))
    assert {"MAVUNO_GEN2_TOKEN_URL", "MAVUNO_GEN2_SIGNING_KID"} <= set(missing)


@pytest.mark.parametrize(("body", "error"), [
    ({"message": {"error": {"code": "REQ-VAL-000", "message": "no"}}}, "RegistryRefused"),
    ({"errors": [{"code": "REQ-VAL-001", "message": "no"}]}, "RegistryRefused"),
    ({"message": {"error": {"code": "SYS-ERR-001", "message": "x"}}}, "RegistryUnavailable"),
    ({"response_header": {"response_status": "ERROR", "response_error_code": "REGP-ERR-001"}},
     "RegistryUnavailable"),
    ({"message": {"error": {"code": ""}}}, "RegistryUnavailable"), ([], "RegistryUnavailable"),
])
def test_the_partner_apis_errors(body, error):
    from mavuno_import_api.gen2.registry import partner_api
    with pytest.raises(getattr(partner_api, error)):
        partner_api.correlation_id(body)


# Files


def test_an_expired_certificate_link_fails_the_household(api, context, registry):
    post(api, record())
    drain(context)
    head = get("ET-0001-1")
    assert (head.state, head.error_code) == ("rejected", "media_expired")
    assert get("ET-0001-1-w").state == "rejected" and registry.calls == []


def test_a_bad_certificate_is_never_sent(api, context, registry):
    post(api, changed(land_certificate_image={
        "filename": "c.txt", "data_base64": base64.b64encode(b"not a certificate").decode()}))
    drain(context)
    assert get("ET-0002-1").error_code == "media_invalid" and registry.calls == []


def test_signed_links_are_not_kept(api, context, registry):
    registry.media["/cert-1.pdf"] = httpx.Response(200, content=PDF)
    post(api, record())
    drain(context)
    with session_scope() as session:
        assert "secret" not in str(session.scalars(select(Intake)).one().raw_payload)
        media = session.scalars(select(Media)).one()
        assert media.source_url is None and "secret" not in media.source_url_redacted


# Registered farmers


def test_an_update_becomes_change_requests_and_waits(api, context, registry):
    register(api, context, registry)
    payload = changed(total_land_area=2.5)
    payload["farmer"]["names"]["english"]["given"] = "Bekele"
    post(api, payload)
    drain(context)
    assert get("ET-0002-1").state == "pending_approval"
    assert farmer_of(registry, "ET-0002-1")["first_name"] == "Abebe"
    # Only what differs. The head's own line in the household changed too, which the registry
    # takes no update to: it is reported, not sent.
    assert set(sections_of(registry)) == {"farmer_personal_details", "farmer_lands"}
    assert any("hh_members" in warning["field"] for warning in get("ET-0002-1").warnings)
    registry.decide()
    drain(context)
    row = get("ET-0002-1")
    assert (row.state, row.operation) == ("registered", "updated")
    assert farmer_of(registry, "ET-0002-1")["first_name"] == "Bekele"
    lands = registry.rows("g2p_register_lands")
    assert len(lands) == 1 and float(lands[0]["land_size"]) == 2.5


def test_an_update_that_changes_nothing_sends_nothing(api, context, registry):
    """The certificate comes inside the record: sent again, it is not uploaded again."""
    register(api, context, registry)
    payload = single()
    payload["submission"]["note"] = "sent again"
    post(api, payload, path="update")
    drain(context)
    assert get("ET-0002-1").state == "registered" and registry.pending() == []
    assert len(registry.documents) == 1


def test_an_update_never_clears_a_field(api, context, registry):
    register(api, context, registry)
    payload = single()
    payload["farmer"]["memberships"] = {}
    payload["farmer"]["production"]["crop_information"] = []
    post(api, payload)
    drain(context)
    assert registry.pending() == [] and get("ET-0002-1").state == "registered"
    assert registry.rows("g2p_register_crops")


def test_a_new_land_goes_and_crops_are_reported(api, context, registry):
    """The registry takes an update to lands, not to crops: a crop change is left out, with a warning."""
    register(api, context, registry)
    payload = single()
    lands = payload["farmer"]["production"]["land_information"]
    lands.insert(0, {"land_id": "LAND-9", "ownership_type": "tenant", "total_land_area": 1,
                     "kebele_code": "70203888013"})
    payload["farmer"]["production"]["crop_information"] = [{"crop_code": "maize"}]
    post(api, payload)
    drain(context)
    assert [row["section_id"] for row in registry.pending()] == ["farmer_lands"]
    assert any("farmer_crops" in warning["field"] for warning in get("ET-0002-1").warnings)
    registry.decide()
    drain(context)
    assert get("ET-0002-1").state == "registered"
    assert registry.rows("g2p_register_lands", land_id="LAND-9")
    assert len(registry.rows("g2p_register_crops")) == 1


def updates(registry):
    return [record for name, record in registry.calls if name == "ingest_data" and "section" in record]


def test_an_update_is_one_signed_message_per_section(api, context, registry):
    """The stand-in checks the signature, the data model and that no row names a record id."""
    register(api, context, registry)
    farmer = farmer_of(registry, "ET-0002-1")
    payload = changed(total_land_area=2.5)
    payload["farmer"]["names"]["english"]["given"] = "Bekele"
    post(api, payload)
    drain(context)
    sent = {record["section"]: record for record in updates(registry)}
    assert set(sent) == {"farmer_personal_details", "farmer_lands"}
    for record in sent.values():
        assert record["functional_record_id"] == farmer["functional_record_id"] and "pula_id" not in record
        assert record["import_source"] == "PULA" and set(record["sections"]) == {record["section"]}
    assert sent["farmer_personal_details"]["sections"]["farmer_personal_details"] == [{"first_name": "Bekele"}]
    (land,) = sent["farmer_lands"]["sections"]["farmer_lands"]
    assert land == {"land_id": "LAND-1", "land_size": 2.5}  # its key, and what changes
    changes = get("ET-0002-1").delivery["changes"]
    assert {change["status"] for change in changes.values()} == {"PENDING"}
    assert all(change["id"] and change["message_id"].endswith(":" + section) for section, change in changes.items())


def on_a_form_not_ours(api, context, registry):
    """A farmer on a pending form this service does not follow, as one staff entered."""
    post(api, single())
    drain(context)
    assert get("ET-0002-1").state == "pending_approval"
    with session_scope() as session:
        session.get_one(Submission, get("ET-0002-1").id).state = "cancelled"


def on_a_form_not_ours(api, context, registry):
    """A farmer on a pending form this service does not follow, as one staff entered."""
    post(api, single())
    drain(context)
    assert get("ET-0002-1").state == "pending_approval"
    with session_scope() as session:
        session.get_one(Submission, get("ET-0002-1").id).state = "cancelled"


def test_a_registry_that_answers_with_the_change_request(api, context, registry):
    """Its Partner API makes the change request at once, and refuses at once while another waits."""
    registry.change_request_at_once = True
    register(api, context, registry)
    farmer = farmer_of(registry, "ET-0002-1")["internal_record_id"]
    registry._create_change_request({
        "register_id": FARMER, "section_register_id": "493153d5-07ef-4743-8efd-07f4099772b9",
        "section_id": "farmer_lands", "tab_id": f"tab-{FARMER}", "internal_record_id": farmer,
        "change_payload": [{"edit_action": "ADD", "land_id": "X", "link_internal_record_id": farmer}]})
    payload = changed(total_land_area=2.5)
    payload["farmer"]["names"]["english"]["given"] = "Bekele"
    post(api, payload)
    drain(context)
    changes = get("ET-0002-1").delivery["changes"]
    assert changes["farmer_personal_details"]["status"] == "PENDING" and changes["farmer_personal_details"]["id"]
    assert changes["farmer_lands"]["status"] == "WAITING"
    registry.decide()
    drain(context)
    registry.decide()
    drain(context)
    assert get("ET-0002-1").state == "registered"
    assert farmer_of(registry, "ET-0002-1")["first_name"] == "Bekele"


def test_a_farmer_on_a_form_is_changed_there(api, context, registry):
    """A record for a farmer still waiting for approval changes its form, not the register."""
    on_a_form_not_ours(api, context, registry)
    payload = changed(total_land_area=2.5)
    payload["farmer"]["names"]["english"]["given"] = "Bekele"
    post(api, payload)
    drain(context)
    row = get("ET-0002-1")
    assert (row.state, row.operation) == ("registered", "updated") and row.internal_record_id is None
    assert {change["status"] for change in row.delivery["changes"].values()} == {"APPLIED"}
    for record in updates(registry):
        assert record["pula_id"] == "ET-0002-1" and "functional_record_id" not in record
    assert registry.pending() == [] and registry.rows("g2p_register_farmers") == []
    form = registry.rows("g2p_intake_form_farmers")[0]
    assert form["first_name"] == "Bekele"
    registry.approve_forms()
    drain(context)
    assert farmer_of(registry, "ET-0002-1")["first_name"] == "Bekele"
    assert float(registry.rows("g2p_register_lands")[0]["land_size"]) == 2.5
    assert get("ET-0002-1").state == "registered"


def test_a_row_a_form_does_not_have_is_refused_and_the_rest_applied(api, context, registry):
    on_a_form_not_ours(api, context, registry)
    payload = single()
    payload["farmer"]["contact"]["phones"].append({"number": "251944000555", "type": "secondary"})
    payload["farmer"]["names"]["english"]["given"] = "Bekele"
    post(api, payload, path="update")
    drain(context)
    row = get("ET-0002-1")
    assert (row.state, row.error_code) == ("rejected", "registry_rejected")
    assert row.error_detail.startswith("farmer_phones: ") and "the form has no phone_number" in row.error_detail
    assert "farmer_personal_details" in row.error_detail.split("(applied: ")[1]
    assert registry.rows("g2p_intake_form_farmers")[0]["first_name"] == "Bekele"


def test_one_section_refused_does_not_stop_the_others(api, context, registry):
    register(api, context, registry)
    real = registry._create_change_request

    def create(payload):
        from gen2_registry import Refusal
        if payload["section_id"] == "farmer_lands":
            raise Refusal("Land size: too big")
        return real(payload)

    registry._create_change_request = create
    payload = changed(total_land_area=2.5)
    payload["farmer"]["names"]["english"]["given"] = "Bekele"
    post(api, payload)
    drain(context)
    registry.decide()
    drain(context)
    row = get("ET-0002-1")
    assert (row.state, row.error_code) == ("rejected", "registry_rejected")
    assert "too big" in row.error_detail and "applied: farmer_personal_details" in row.error_detail


def test_a_reviewer_can_turn_an_update_down(api, context, registry):
    register(api, context, registry)
    post(api, changed(total_land_area=2.5))
    drain(context)
    registry.decide(status="REJECTED", remarks="not his land")
    drain(context)
    row = get("ET-0002-1")
    assert row.state == "rejected_by_reviewer" and "not his land" in row.error_detail


def test_an_update_waits_behind_someone_elses_change_request(api, context, registry):
    register(api, context, registry)
    farmer = farmer_of(registry, "ET-0002-1")["internal_record_id"]
    registry._create_change_request({
        "register_id": FARMER, "section_register_id": "493153d5-07ef-4743-8efd-07f4099772b9",
        "section_id": "farmer_lands", "tab_id": f"tab-{FARMER}", "internal_record_id": farmer,
        "change_payload": [{"edit_action": "ADD", "land_id": "X", "link_internal_record_id": farmer}]})
    post(api, changed(total_land_area=2.5))
    drain(context, 6)
    assert get("ET-0002-1").state == "pending_approval" and len(registry.pending()) == 1
    assert get("ET-0002-1").delivery["changes"]["farmer_lands"]["status"] == "WAITING"
    registry.decide()
    drain(context)
    assert len(registry.pending()) == 1  # ours, now
    # Sent again once, under a new id: a message id is taken once.
    assert get("ET-0002-1").delivery["changes"]["farmer_lands"]["attempt"] == 2
    registry.decide()
    drain(context)
    assert get("ET-0002-1").state == "registered"
    assert float(registry.rows("g2p_register_lands", land_id="LAND-1")[0]["land_size"]) == 2.5


def test_a_lost_answer_never_asks_for_a_change_twice(api, context, registry):
    register(api, context, registry)
    registry.lose_answer_of = "ingest_data"
    post(api, changed(total_land_area=2.5))
    drain(context, 5)
    assert len(registry.rows("g2p_register_change_requests")) == 1
    registry.decide()
    drain(context)
    assert get("ET-0002-1").state == "registered"


def test_a_new_member_joins_the_household_on_update(api, context, registry):
    register(api, context, registry)
    bigger = record()
    bigger["source_metadata"]["farm_id"] = "ET-0002-1"
    bigger["farmer"]["national_id"]["value"] = "444455556666"
    bigger["farmer"]["production"]["land_information"][0]["land_certificate_image"] = dict(INLINE_CERTIFICATE)
    post(api, bigger)
    drain(context)
    registry.decide()
    drain(context)
    assert get("ET-0002-1").state == "registered"
    registry.approve_forms()
    drain(context)
    assert get("ET-0001-1-w").state == "registered"
    # The member is a farmer of the household; the head's roster is not changed by an update.
    assert len(registry.rows("g2p_register_household_members")) == 1  # as the head first sent it
    assert any("hh_members" in warning["field"] for warning in get("ET-0002-1").warnings)
    household = registry.rows("g2p_register_households")[0]["internal_record_id"]
    assert farmer_of(registry, "ET-0001-1-w")["link_internal_record_id"] == household


def test_a_certificate_already_held_is_not_fetched_again(api, context, registry):
    register(api, context, registry)
    held = registry.rows("g2p_register_lands")[0]["certificate_storage_id"]
    post(api, changed(land_certificate_image=URL, total_land_area=3.0))  # the link has expired
    drain(context)
    registry.decide()
    drain(context)
    land = registry.rows("g2p_register_lands")[0]
    assert land["certificate_storage_id"] == held and float(land["land_size"]) == 3.0


def test_the_primary_phone_moves(api, context, registry):
    register(api, context, registry)
    payload = single()
    payload["farmer"]["contact"]["phones"] = [{"number": "251944000444", "type": "primary"}]
    post(api, payload)
    drain(context)
    registry.decide()
    drain(context)
    primary = [row["phone_number"] for row in registry.rows("g2p_register_farmer_phones") if row["is_primary"]]
    assert primary == ["944000444"]


# Consent


@pytest.fixture
def consent(registry):
    """A registry new enough to ask for the farmer's consent."""
    tables = ("g2p_intake_form_farmers", "g2p_register_farmers")
    with registry.engine.begin() as connection:
        for table in tables:
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN consent_form boolean")
        connection.exec_driver_sql("""UPDATE g2p_register_sections SET section_ui_schema = jsonb_insert(
            section_ui_schema::jsonb, '{panels,0,widgets,0}', '{"widget": "radio", "widget-data-path":
            "a1a4d25a-1cd4-4356-abac-985a0b3c6bcd.consent_form"}') WHERE section_id = 'farmer_identity'""")
    yield
    with registry.engine.begin() as connection:
        for table in tables:
            connection.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN consent_form")


def test_consent_is_sent_as_yes(api, context, registry, consent):
    register(api, context, registry)
    assert farmer_of(registry, "ET-0002-1")["consent_form"] is True


def test_consent_is_left_out_where_the_registry_does_not_ask(api, context, registry):
    register(api, context, registry)
    post(api, changed(total_land_area=2.5))
    drain(context)
    assert "consent_form" not in str(registry.calls)
    assert not any("consent" in str(warning) for warning in get("ET-0002-1").warnings)


@pytest.mark.parametrize(("stored", "wanted"), [(None, True), (False, False)])
def test_a_recorded_no_is_never_turned_into_a_yes(api, context, registry, consent, stored, wanted):
    register(api, context, registry)
    registry.update("g2p_register_farmers", farmer_of(registry, "ET-0002-1")["internal_record_id"],
                    consent_form=stored)
    post(api, changed(total_land_area=2.5))
    drain(context)
    registry.decide()
    drain(context)
    assert get("ET-0002-1").state == "registered"
    assert farmer_of(registry, "ET-0002-1")["consent_form"] is wanted


# Which farmer


def test_a_farm_id_is_never_changed(api, context, registry):
    register(api, context, registry)
    post(api, single("ET-NEW", "444455556666"), path="update")
    drain(context)
    assert get("ET-NEW").error_code == "farmer_mismatch"
    post(api, single("ET-NEW2", "444455556666"))
    drain(context)
    assert get("ET-NEW2").error_code == "id_duplicate"
    assert registry.pending() == []


def test_a_missing_farm_id_is_never_filled_in(api, context, registry):
    """The registry sets no pula_id through an update: the rest is changed, the farm_id reported."""
    registry.insert("g2p_register_farmers", internal_record_id="legacy", functional_record_id="FR-1",
                    foundational_id="4444 5555 6666", record_status="ACTIVE")
    post(api, single("ET-NEW", "444455556666"))
    drain(context)
    assert "with no farm_id" in get("ET-NEW").error_detail
    payload = single("ET-NEW", "444455556666")
    payload["source_metadata"]["again"] = True
    post(api, payload, path="update")
    drain(context)
    registry.decide()
    drain(context)
    assert registry.rows("g2p_register_farmers", internal_record_id="legacy")[0]["pula_id"] is None
    assert not any("pula_id" in str(record) for name, record in registry.calls if name == "ingest_data")
    assert any("pula_id" in warning["field"] for warning in get("ET-NEW").warnings)


def test_update_never_creates(api, context, registry):
    post(api, single(), path="update")
    post_land(api, "ET-NOBODY", "999988887777")
    drain(context)
    assert get("ET-0002-1").error_code == get("ET-NOBODY").error_code == "farmer_not_found"
    assert registry.calls == []


def test_two_different_farmers_are_never_guessed_between(api, context, registry):
    registry.insert("g2p_register_farmers", internal_record_id="a", pula_id="ET-0002-1",
                    record_status="ACTIVE")
    registry.insert("g2p_register_farmers", internal_record_id="b", foundational_id="444455556666",
                    pula_id="ET-Z", record_status="ACTIVE")
    post(api, single())
    drain(context)
    assert get("ET-0002-1").error_code == "farmer_mismatch"


def test_odk_farmers_are_left_alone(api, context, registry):
    registry.insert("g2p_register_farmers", internal_record_id="o", foundational_id="444455556666",
                    import_source="ODK", record_status="ACTIVE")
    post(api, single())
    drain(context)
    assert get("ET-0002-1").state == "skipped" and registry.calls == []


def test_updates_can_be_switched_off(api, context, registry):
    register(api, context, registry)
    context.register.settings = context.settings.model_copy(update={"allow_updates": False})
    post(api, changed(total_land_area=3.0))
    drain(context)
    assert get("ET-0002-1").state == "skipped" and registry.pending() == []


# Land information


def test_land_information_is_one_change_request(api, context, registry):
    register(api, context, registry)
    post_land(api)
    drain(context)
    assert [row["section_id"] for row in registry.pending()] == ["farmer_lands"]
    registry.decide()
    drain(context)
    assert get("ET-0002-1").state == "registered"
    assert {row["land_id"] for row in registry.rows("g2p_register_lands")} == {"LAND-1", "LAND-2"}


def test_land_information_waits_for_a_farmer_on_its_way(api, context, registry):
    post(api, single())
    post_land(api)
    drain(context)
    assert (get("ET-0002-1").role, get("ET-0002-1").state) == ("land_update", "waiting_for_head")
    registry.approve_forms()
    drain(context)
    assert len(registry.pending()) == 1


def test_a_lands_kebele_must_be_in_the_farmers_woreda(api, context, registry):
    register(api, context, registry)
    registry.update("g2p_register_farmers", farmer_of(registry, "ET-0002-1")["internal_record_id"],
                    geo_code_hierarchy_json={"hierarchy": [
                        {"level_mnemonic": "WOREDA", "level_value_id": "ET999999"}]})
    post_land(api)
    drain(context)
    assert get("ET-0002-1").error_code == "location_unmapped" and registry.pending() == []


# Wiring


def test_the_switch_brings_in_the_routes_and_the_tasks():
    import os
    import subprocess
    import sys

    code = """
from mavuno_import_api.celery_app import celery_app
celery_app.loader.import_default_modules()
from mavuno_import_api.main import app
def paths(routes):
    for r in routes:
        if hasattr(r, 'path'): yield r.path
        for inner in getattr(getattr(r, 'original_router', None), 'routes', []): yield inner.path
print('mavuno_import_api.gen2.process_submission' in celery_app.tasks,
      'gen2-dispatch-due' in (celery_app.conf.beat_schedule or {}),
      any('/update' in p for p in paths(app.routes)))
"""
    def run(target):
        env = {"PATH": "/usr/bin:/bin", "MAVUNO_IMPORT_WRITE_TARGET": target, "MAVUNO_API_KEY": "k",
               "DATABASE_URL": "postgresql://nobody@127.0.0.1:1/none", "HOME": os.environ["HOME"]}
        done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd="/")
        assert done.returncode == 0, done.stderr[-1500:]
        return done.stdout.split()[:2]

    assert run("gen2_intake") == ["True", "True"]
    assert run("staging") == ["False", "False"]
