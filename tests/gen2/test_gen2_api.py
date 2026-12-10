import pytest
ADMIN_KEY = "admin-key"
from gen2_records import single


def test_key_is_required(api):
    response = api.post("/mavuno/imports/batch", json={"records": [{"payload": {}}]},
                        headers={"X-Mavuno-Api-Key": "wrong"})
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid or missing API key."}


def test_empty_configured_key_never_matches(api, monkeypatch):
    from mavuno_import_api.gen2.api import auth
    from mavuno_import_api.gen2.config import Settings
    monkeypatch.setattr(auth, "get_settings", lambda: Settings(api_key=""))
    assert api.get("/mavuno/imports/summary", headers={"X-Mavuno-Api-Key": ""}).status_code == 401


def test_swagger_has_authorize_and_sample_requests(api):
    spec = api.get("/openapi.json").json()
    assert spec["components"]["securitySchemes"]["Pula API key"]["name"] == "X-Mavuno-Api-Key"
    assert spec["paths"]["/mavuno/imports/batch"]["post"]["security"] == [{"Pula API key": []}]
    assert api.get("/docs").status_code == 200
    for path in ("batch", "update", "land-information"):
        body = spec["paths"][f"/mavuno/imports/{path}"]["post"]["requestBody"]["content"]["application/json"]
        assert body["examples"], path


@pytest.mark.parametrize("records", [[], [{"payload": {}}] * 11])
def test_batch_size_limits(api, records):
    assert api.post("/mavuno/imports/batch", json={"records": records}).status_code == 422


def test_old_response_shape_is_kept(api):
    request = {"records": [{"record_id": "a", "payload": single()}]}
    body = api.post("/mavuno/imports/batch", json=request).json()
    assert {"source", "batch_reference", "import_xmlid", "storage_table", "total_records", "chunk_size",
            "chunk_count", "processed", "succeeded", "skipped", "queued", "failed", "chunks"} <= body.keys()
    assert body["chunks"][0]["results"][0]["intake_id"] == 1


def test_legacy_template_wrapper_is_unwrapped(api):
    wrapped = {"batch_request_template": {"records": [{"payload": single()}]}}
    assert api.post("/mavuno/imports/batch", json=wrapped).json()["queued"] == 1


def test_stop_on_error(api):
    bad = single("ET-0003-1", "777788889999")
    bad["farmer"] = {}
    body = api.post("/mavuno/imports/batch", json={"stop_on_error": True, "records": [
        {"payload": bad}, {"payload": single()}]}).json()
    assert body["processed"] == 1


def test_contract_error_is_stored_and_reported(api):
    body = api.post("/mavuno/imports/batch", json={"records": [{"payload": {"source_metadata": {}}}]}).json()
    outcome = body["chunks"][0]["results"][0]
    assert outcome["reason"] == "contract_invalid"
    assert api.get(f"/mavuno/imports/{outcome['intake_id']}").json()["status"] == "rejected"


def test_land_information_needs_a_land_id_on_every_item(api):
    record = {"record_id": "r", "farm_id": "ET-1", "national_id": {"type": "uid", "value": "111122223333"},
              "land_information": [{"ownership_type": "tenant", "total_land_area": 1}]}
    assert api.post("/mavuno/imports/land-information", json={"records": [record]}).status_code == 422


def test_summary_and_dashboard(api):
    api.post("/mavuno/imports/batch", json={"records": [{"payload": single()}]})
    assert api.get("/mavuno/imports/summary").json()["submissions"]["counts"] == {"validated": 1}
    assert "Pula import status" in api.get("/mavuno/status").text


def test_failure_csv_neutralises_formulas(api):
    bad = single()
    bad["source_metadata"]["farm_id"] = "=HYPERLINK(1)"
    bad["farmer"]["location"]["kebele_code"] = "999"
    api.post("/mavuno/imports/batch", json={"records": [{"payload": bad}]})
    text = api.get("/mavuno/imports/failures", params={"format": "csv"}).text
    assert "'=HYPERLINK" in text and ",=HYPERLINK" not in text


def test_admin_needs_its_own_key(api):
    assert api.post("/admin/crosswalk/reload").status_code == 401
    response = api.post("/admin/crosswalk/reload", headers={"X-Admin-Api-Key": ADMIN_KEY})
    assert response.json()["kebeles"] == 1


def test_oversized_request(api, monkeypatch):
    from mavuno_import_api.gen2.api import app as module
    from mavuno_import_api.gen2.config import Settings
    monkeypatch.setattr(module, "get_settings", lambda: Settings(max_request_bytes=10))
    assert api.post("/mavuno/imports/batch", json={"records": [{"payload": single()}]}).status_code == 413


def test_local_only_location_ids_are_refused_unless_asked_for(api, tmp_path):
    from mavuno_import_api.gen2.crosswalk.loader import import_geo
    from mavuno_import_api.gen2.db import session_scope
    path = tmp_path / "geo.csv"
    path.write_text("pula_kebele_code,kebele_name,mds_kebele_id\n1,Menena,kebele-ET1\n", encoding="utf-8")
    with session_scope() as session, pytest.raises(ValueError, match="local stack"):
        import_geo(session, path)


def test_a_crosswalk_outside_the_pack_stops_intake(api):
    from sqlalchemy import text

    from mavuno_import_api.gen2.crosswalk import loader
    from mavuno_import_api.gen2.db import session_scope
    with session_scope() as session:
        session.execute(text("INSERT INTO pula_gen2.crosswalk_code (attribute_id, pula_code, mds_value_code, active) "
                             "VALUES ('LANGUAGE', 'xx', 'KLINGON', true)"))
    loader.invalidate()
    try:
        with session_scope() as session, pytest.raises(ValueError, match="outside the ETH-OAN pack"):
            loader.cached(session)
    finally:
        with session_scope() as session:
            session.execute(text("DELETE FROM pula_gen2.crosswalk_code WHERE pula_code = 'xx'"))
        loader.invalidate()


@pytest.mark.parametrize(("path", "example"), [
    ("batch", "farmer"), ("batch", "household"), ("update", "farmer-update"),
    ("land-information", "land-information")])
def test_examples_are_accepted(api, path, example):
    import json

    from mavuno_import_api.gen2.api.routes_imports import EXAMPLES
    body = api.post(f"/mavuno/imports/{path}", json=json.loads((EXAMPLES / f"{example}.json").read_text()))
    assert body.status_code == 200, body.text
    results = [r for chunk in body.json()["chunks"] for r in chunk["results"]]
    assert all(r["status"] in ("queued", "skipped") for r in results), results
