"""The registry's side of the tests: its real tables, and a stand-in for its Partner and Staff APIs.

fixtures/registry_schema.sql is dumped from a running registry's database (tables only, no
rows), so a column the service gets wrong fails here. The stand-in keeps the registry's
rules that matter to us: the signature on a message, a message id taken once, the CSRF pair, one undecided change request per record and section, and the fields a
section's screen allows.
"""
import base64
import hashlib
import json
import re
import uuid
from itertools import count

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import Engine, text

FARMER = "a1a4d25a-1cd4-4356-abac-985a0b3c6bcd"
HOUSEHOLD = "9055ab43-c85d-4833-bd00-ca657bb72644"
# register id -> (mnemonic, its table, the register it belongs to)
REGISTERS = {
    FARMER: ("Farmer", "farmers", HOUSEHOLD),
    HOUSEHOLD: ("Household", "households", None),
    "52979fdd-220c-48dd-8de0-0a434e786427": ("HouseholdMember", "household_members", HOUSEHOLD),
    "c4f1d8e2-7a9b-4c5d-8e6f-1a2b3c4d5e6f": ("FarmerPhone", "farmer_phones", FARMER),
    "493153d5-07ef-4743-8efd-07f4099772b9": ("Land", "lands", FARMER),
    "5fa096f8-ffdc-4b0a-ab16-9ca386c23310": ("Crop", "crops", "493153d5-07ef-4743-8efd-07f4099772b9"),
    "18df8370-3e9a-493f-aa27-fc1b9e05629c": ("FarmInputs", "farm_inputs",
                                             "493153d5-07ef-4743-8efd-07f4099772b9"),
    "4bcb88a3-fc5e-44d2-abc6-e2c68670c5bb": ("Livestock", "livestocks",
                                             "493153d5-07ef-4743-8efd-07f4099772b9"),
    "495f251c-83a5-4025-a307-1925712c9d0b": ("MembershipDetails", "membership_details", FARMER),
}
BY_TABLE = {table: register for register, (_, table, _) in REGISTERS.items()}
CROP = BY_TABLE["crops"]

# (section, the register its screen is on, the register of its rows, its fields), as on the
# registry's screens: editable unless it says otherwise.
SECTIONS = (
    ("farmer_identity", FARMER, FARMER, "foundational_id has_national_id odk_farmer_id pula_id rid"),
    ("farmer_personal_details", FARMER, FARMER,
     "birth_date birth_date_ec education_level estimated_age first_name first_name_local gender "
     "language_spoken last_name last_name_local marital_status middle_name middle_name_local"),
    ("farmer_phones", FARMER, BY_TABLE["farmer_phones"],
     "country_code is_primary phone_e164 phone_number phone_type"),
    ("farmer_location", FARMER, FARMER,
     "geo_code_hierarchy_json geo_lowest_level_value_id latitude longitude"),
    ("farmer_socio_economic_health", FARMER, FARMER,
     "disabled farming_type income_sources is_farmer is_psnp_user source_of_income_other"),
    ("farmer_membership", FARMER, BY_TABLE["membership_details"],
     "is_primary_cooperative_member primary_cooperative_name is_farmer_cluster_member"),
    ("farmer_lands", FARMER, BY_TABLE["lands"],
     "certificate_storage_id land_id land_kebele land_ownership_type land_size unit"),
    ("farmer_crops", FARMER, CROP, "commodity end_use link_internal_record_id planted_date season"),
    ("farmer_livestock", FARMER, BY_TABLE["livestocks"], "head_count livestock_type link_internal_record_id"),
    ("farmer_farm_inputs", FARMER, BY_TABLE["farm_inputs"],
     "access_to_machinery fertilizer_use link_internal_record_id machinery_types water_sources"),
    ("farmer_enumerator", FARMER, FARMER, "data_collection_date enumerator_name enumerator_user_id"),
    ("household_information", HOUSEHOLD, HOUSEHOLD,
     "size_of_group number_of_male_members number_of_female_members other_farmer_in_household "
     "other_land_owner"),
    ("household_household_household_member_section_02", HOUSEHOLD, BY_TABLE["household_members"],
     "birth_date first_name gender is_head last_name middle_name relationship_to_the_head"),
)
READ_ONLY = {"farmer_enumerator"}


SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
SIGNING_PEM = SIGNING_KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()).decode()
# Message section -> the table of its rows. Any other is the farmer's own.
MESSAGE_TABLES = {"farmer_phones": "farmer_phones", "household_information": "households",
                  "hh_members": "household_members", "farmer_lands": "lands",
                  "farmer_crops_intake": "crops", "farmer_farm_inputs_intake": "farm_inputs",
                  "farmer_livestock_intake": "livestocks", "farmer_membership": "membership_details"}


class Refusal(Exception):
    pass


class FakeRegistry:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.media: dict[str, httpx.Response] = {}  # what Pula's file storage answers, by path
        self.calls: list[tuple[str, dict]] = []
        self.documents: dict[str, bytes] = {}
        self.forms: dict[str, dict[str, dict[str, dict]]] = {}  # form -> table -> row id -> row
        self.messages: dict[str, dict] = {}  # message id -> message
        self.lacks: str | None = None  # what the form still needs: it is left as a draft
        self.fails: str | None = None  # the code the pipeline fails with
        self.down = False
        self.refuse: dict[str, str] = {}  # path ending -> the registry's reason
        self.lose_answer_of: str | None = None  # done, but the answer never arrives
        self.tokens = count(1)
        self.reject_token = False

    # The tables

    def rows(self, table: str, **where: str) -> list[dict]:
        clause = " AND ".join(f"{key} = :{key}" for key in where) or "TRUE"
        with self.engine.connect() as connection:
            return [dict(row) for row in connection.execute(
                text(f"SELECT * FROM {table} WHERE {clause}"), where).mappings()]

    def insert(self, table: str, **values) -> None:
        with self.engine.begin() as connection:
            columns = {row[0]: row for row in connection.execute(text(
                "SELECT column_name, data_type, is_nullable, column_default FROM "
                "information_schema.columns WHERE table_name = :t"), {"t": table})}
            blank = {"boolean": False, "integer": 0, "double precision": 0, "numeric": 0, "jsonb": "{}",
                     "json": "{}", "timestamp without time zone": "2026-01-01", "date": "2026-01-01"}
            row = {name: blank.get(kind, "x") for name, kind, nullable, default in columns.values()
                   if nullable == "NO" and default is None}
            row.update({key: json.dumps(value) if isinstance(value, dict | list) else value
                        for key, value in values.items() if key in columns})
            names, binds = ", ".join(row), ", ".join(f":{name}" for name in row)
            connection.execute(text(f"INSERT INTO {table} ({names}) VALUES ({binds})"), row)

    def update(self, table: str, record_id: str, **values) -> None:
        values = {key: json.dumps(value) if isinstance(value, dict | list) else value
                  for key, value in values.items()}
        sets = ", ".join(f"{key} = :{key}" for key in values)
        with self.engine.begin() as connection:
            connection.execute(text(f"UPDATE {table} SET {sets} WHERE internal_record_id = :_id"),
                               {**values, "_id": record_id})

    def seed(self) -> None:
        with self.engine.begin() as connection:
            tables = connection.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars().all()
            connection.execute(text("TRUNCATE " + ", ".join(tables)))
        for register, (mnemonic, _, master) in REGISTERS.items():
            self.insert("g2p_register_definitions", register_id=register, register_mnemonic=mnemonic,
                        master_register_id=master)
        for register in (FARMER, HOUSEHOLD):
            self.insert("g2p_register_ui_tabs", tab_id=f"tab-{register}", register_id=register,
                        is_active=True)
        for order, (section, screen, register, fields) in enumerate(SECTIONS):
            widgets = [{"widget": "text", "widget-data-path": f"{register}.{field}"}
                       for field in fields.split()]
            if register != screen:
                widgets = [{"widget": "table",
                            "widget-data-columns": [{"column-key": field} for field in fields.split()]}]
            self.insert("g2p_register_sections", section_id=section, register_id=screen,
                        section_register_id=register, section_mnemonic=section, section_ui_schema={
                            "section-editable": section not in READ_ONLY, "panels": [{"widgets": widgets}]})
            self.insert("g2p_register_ui_tab_sections", tab_section_id=section, register_id=screen,
                        tab_id=f"tab-{screen}", section_id=section, section_order=order)

    # Pula's file storage, and the Staff API

    def files(self, request: httpx.Request) -> httpx.Response:
        return self.media.get(request.url.path, httpx.Response(403))

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/token":
            return httpx.Response(200, json={"access_token": f"t{next(self.tokens)}", "expires_in": 300})
        if path == "/partner/ingest_data":
            return self._ingest(request)
        assert request.headers["cookie"] == f"X-CSRF-Token={request.headers['x-csrf-token']}"
        if self.reject_token:
            self.reject_token = False
            return httpx.Response(401)
        if self.down:
            return httpx.Response(503, text="unavailable")
        name = path.rsplit("/", 1)[-1]
        try:
            if name == "upload_documents":
                payload, answer = {}, self._upload(request)
            else:
                payload = json.loads(request.content)["request_body"]["request_payload"]
                for ending, reason in self.refuse.items():
                    if name.startswith(ending):
                        raise Refusal(reason)
                answer = getattr(self, f"_{name}")(payload)
        except Refusal as refusal:
            return httpx.Response(200, json={"response_header": {
                "response_status": "ERROR", "response_error_code": "REQ-VAL-001",
                "response_error_message": str(refusal)}, "response_body": {"response_payload": None}})
        self.calls.append((name, payload))
        if self.lose_answer_of == name:
            self.lose_answer_of = None
            raise httpx.ReadTimeout("lost", request=request)
        return httpx.Response(200, json={"response_header": {"response_status": "SUCCESS"},
                                         "response_body": {"response_payload": answer}})

    def _upload(self, request: httpx.Request) -> dict:
        content = re.search(rb'name="documents".*?\r\n\r\n(.*?)\r\n--', request.content, re.DOTALL).group(1)
        document = f"doc-{len(self.documents) + 1}"
        self.documents[document] = content
        return {"documents": [{"document_id": document}]}

    # Intake forms

    def _ingest(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            return httpx.Response(503, text="unavailable")
        assert request.url.params["data_model"] == "PULA_TO_FARMER_INTAKE"
        body = json.loads(request.content)
        header, message = body["header"], body["message"]
        # As farmer-registry ingestion_pipeline/signature.py checks it.
        assert (header["sender_id"], header["signature_algorithm"]) == ("pula-partner", "RS256")
        assert jwt.get_unverified_header(body["signature"])["kid"] == "k1"
        claims = jwt.decode(body["signature"], SIGNING_KEY.public_key(), algorithms=["RS256"],
                            issuer="pula-partner", options={"require": ["iat", "exp"]})
        canonical = json.dumps(message, sort_keys=True, separators=(",", ":")).encode()
        assert claims["message_id"] == header["message_id"] and claims["exp"] - claims["iat"] <= 300
        assert claims["body_sha256"] == hashlib.sha256(canonical).hexdigest()
        (response,) = message["search_response"]
        assert response["data"]["reg_type"] == response["data"]["reg_record_type"] == "Farmer"
        (record,) = response["data"]["reg_records"]
        if reason := self.refuse.get("ingest_data"):
            return httpx.Response(200, json={"message": {
                "error": {"code": "REQ-VAL-000", "message": reason}, "correlation_id": ""}})
        self.calls.append(("ingest_data", record))
        if header["message_id"] not in self.messages:
            self.messages[header["message_id"]] = message
            self._intake(header["message_id"], record)
        assert self.messages[header["message_id"]] == message, "the same id with another message"
        if self.lose_answer_of == "ingest_data":
            self.lose_answer_of = None
            raise httpx.ReadTimeout("lost", request=request)
        return httpx.Response(200, json={"message": {
            "ack_status": "ACK", "error": {"code": "", "message": ""}, "correlation_id": "c-1"}})

    def _intake(self, message_id: str, record: dict) -> None:
        """What the registry's workers do with a message: the Pula enricher, then the form."""
        submission = str(uuid.uuid4())
        assert "head_pula_id" not in record, "the registry names a member's household by its id"
        household = record.get("head_household_id")
        heads = [row for row in self.rows("g2p_register_farmers", link_internal_record_id=household)
                 if row["is_household_head"] and row["record_status"] == "ACTIVE"
                 and str(row.get("import_source") or "").upper() == "PULA"] if household else []
        # As the registry's enricher refuses it.
        fails = self.fails or ("Household head: no single approved registered head from this source has "
                               "this household" if household and len(heads) != 1 else None)
        self.insert("incoming_raw_data", ingest_id=message_id, partner_id="pula-partner",
                    ingest_message_id=message_id, classification_status="PROCESSED")
        status = "FAILED" if fails else "PROCESSED"
        self.insert("incoming_classified_data", ingest_id=message_id, transformation_status=status,
                    transformation_latest_error_code=fails, ingestion_status="PENDING",
                    intake_form_submission_id=None if fails else submission)
        if fails:
            return
        farmer_id, household_id = str(uuid.uuid4()), str(uuid.uuid4())
        farmer: dict = {}
        tables: dict[str, dict[str, dict]] = {"farmers": {farmer_id: farmer}}
        lands = {land["land_ref"]: str(uuid.uuid4()) for land in record["sections"].get("farmer_lands", [])}
        for section, rows in record["sections"].items():
            for source in rows:
                row = {key: self._stored(value) for key, value in source.items()}
                if section not in MESSAGE_TABLES:
                    farmer.update(row)
                    continue
                table = MESSAGE_TABLES[section]
                reference, link = row.pop("land_ref", None), row.pop("link_land_ref", None)
                row_id = household_id if table == "households" else lands.get(reference) or str(uuid.uuid4())
                if table != "households":
                    row["link_internal_record_id"] = household_id if table == "household_members" else \
                        lands.get(link, farmer_id)
                tables.setdefault(table, {})[row_id] = {**row, "internal_record_id": row_id}
        if household:
            farmer["link_internal_record_id"] = household
        farmer["internal_record_id"] = farmer_id
        self.insert("g2p_intake_form_submissions", submission_id=submission, approval_status="PENDING",
                    application_reference=submission[:20], remarks=self.lacks,
                    draft_status="DRAFT" if self.lacks else "FINAL")
        self.insert("g2p_intake_form_farmers", **{**farmer, "submission_id": submission})
        self.forms[submission] = tables

    def _stored(self, value):
        if not (isinstance(value, dict) and value.get("__type") == "File"):
            return value
        document = f"doc-{len(self.documents) + 1}"
        self.documents[document] = base64.b64decode(value["data"])
        return document

    def _form(self, submission: str, **values) -> None:
        sets = ", ".join(f"{key} = :{key}" for key in values)
        with self.engine.begin() as connection:
            connection.execute(text(f"UPDATE g2p_intake_form_submissions SET {sets} "
                                    "WHERE submission_id = :_id"), {**values, "_id": submission})

    def waiting_forms(self) -> list[str]:
        return [str(row["submission_id"]) for row in self.rows("g2p_intake_form_submissions")
                if row["draft_status"] == "FINAL" and row["approval_status"] == "PENDING"]

    def approve_forms(self) -> int:
        """What the approvers and the registry's workers do: the form's rows join the register."""
        waiting = self.waiting_forms()
        for submission in waiting:
            tables = self.forms[submission]
            household = next(iter(tables.get("households", {})), None)
            for table, rows in tables.items():
                for record_id, row in rows.items():
                    extra = {}
                    if table in ("farmers", "households"):
                        extra["functional_record_id"] = f"FR-{record_id[:8]}"
                    if table == "farmers":
                        extra["link_internal_record_id"] = row.get("link_internal_record_id") or household
                    self.insert(f"g2p_register_{table}", **{
                        **row, **extra, "internal_record_id": record_id, "record_status": "ACTIVE"})
            self._form(submission, approval_status="APPROVED")
        return len(waiting)

    def reject_forms(self, reason: str) -> None:
        for submission in self.waiting_forms():
            self._form(submission, approval_status="REJECTED", remarks=reason)

    # Change requests

    def _create_change_request(self, payload: dict) -> dict:
        section = next((item for item in SECTIONS if item[0] == payload["section_id"]), None)
        assert section is not None and section[0] not in READ_ONLY, payload["section_id"]
        assert (payload["register_id"], payload["section_register_id"]) == section[1:3]
        assert payload["tab_id"] == f"tab-{section[1]}"
        allowed = {*section[3].split(), "consent_form", "edit_action", "internal_record_id", "link_internal_record_id"}
        for row in payload["change_payload"]:
            if extra := set(row) - allowed:
                raise Refusal(f"fields not allowed: {sorted(extra)}")
            if section[1] == section[2] and row["edit_action"] != "UPDATE":
                raise Refusal("Action ADD is not allowed for this change request.")
            if row["edit_action"] == "ADD" and not row.get("link_internal_record_id"):
                raise Refusal("link_internal_record_id is required for table ADD payloads.")
        if self.pending(payload["internal_record_id"], payload["section_id"]):
            raise Refusal("A pending change request already exists for this record and section")
        request = str(uuid.uuid4())
        self.insert("g2p_register_change_requests", change_request_id=request,
                    register_id=payload["register_id"], tab_id=payload["tab_id"],
                    section_id=payload["section_id"], section_register_id=payload["section_register_id"],
                    internal_record_id=payload["internal_record_id"], approval_status="PENDING")
        self.insert("g2p_register_change_request_payloads", change_request_id=request,
                    change_payload=payload["change_payload"])
        return {"change_request_id": request}

    def pending(self, record: str | None = None, section: str | None = None) -> list[dict]:
        return [row for row in self.rows("g2p_register_change_requests", approval_status="PENDING")
                if record in (None, row["internal_record_id"]) and section in (None, row["section_id"])]

    def decide(self, section: str | None = None, status: str = "APPROVED", remarks: str | None = None) -> int:
        waiting = self.pending(section=section)
        for request in waiting:
            if status == "APPROVED":
                self._apply(request)
            with self.engine.begin() as connection:
                connection.execute(text(
                    "UPDATE g2p_register_change_requests SET approval_status = :status, remarks = :remarks "
                    "WHERE change_request_id = :id"),
                    {"status": status, "remarks": remarks, "id": request["change_request_id"]})
        return len(waiting)

    def _apply(self, request: dict) -> None:
        table = f"g2p_register_{REGISTERS[request['section_register_id']][1]}"
        payload = self.rows("g2p_register_change_request_payloads",
                            change_request_id=request["change_request_id"])[0]["change_payload"]
        for row in payload:
            row = dict(row)
            action = row.pop("edit_action")
            record = row.pop("internal_record_id", None) or request["internal_record_id"]
            if action == "ADD":
                self.insert(table, **{**row, "internal_record_id": record, "record_status": "ACTIVE"})
            else:
                self.update(table, record, **row)
