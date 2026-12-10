from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from copy import deepcopy
from pathlib import Path
from typing import Any
import base64
import hashlib
import json
import logging
import mimetypes
import os
import re
import xmlrpc.client

from .config import Settings


logger = logging.getLogger(__name__)

_UID_RE = re.compile(r"^\d{4} \d{4} \d{4}$")
_RID_RE = re.compile(r"^\d{29}$")
_FAN_RE = re.compile(r"^\d{16}$")
_PHONE_RE = re.compile(r"^\+?251[79]\d{8}$")
_DIGITS_RE = re.compile(r"\D+")
_LOCATION_TABLES = {"g2p_region", "g2p_zone", "g2p_woreda", "g2p_kebele"}
_FINALIZED_FARMER_ODK_ACK_RE = re.compile(r"^[A-Z]{3}-\d{4}-\d{4}-\d{4}-\d{4}-\d{6}$")
_FINALIZED_FARMER_ODK_ACK_SQL_RE = r"^[A-Z]{3}-[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{6}$"
IMPORT_SOURCE_CODE = "pula"

_NAME_ALLOWED_EXTRA_CHARS = {" ", "-", "'", "’"}
_YES_NO_VALUES = {"yes", "no"}
_FARMING_TYPE_VALUES = {"crop_farming", "livestock_farming", "mixed_farming"}
_EDUCATION_VALUES = {"illiterate", "read_write", "basic", "intermediary", "higher_education"}
_MARITAL_STATUS_VALUES = {"single", "married", "divorced", "widowed"}


def _is_valid_name_part(value: Any) -> bool:
    text = _clean_text(value)
    if not text or len(text) <= 1:
        return False
    return all(char.isalpha() or char in _NAME_ALLOWED_EXTRA_CHARS for char in text)


@dataclass(frozen=True)
class DirectImportResult:
    partner_id: int | None
    partner_name: str | None
    created: bool
    skipped: bool = False
    reason: str | None = None
    member_farmers: list[tuple[int, dict[str, Any]]] = field(default_factory=list)


@dataclass(frozen=True)
class ImageAttachmentResult:
    storage_file_id: int
    land_information_id: int


@dataclass(frozen=True)
class LandInformationUpdateResult:
    partner_id: int | None
    partner_name: str | None
    status: str
    land_records_processed: int = 0
    reason: str | None = None


class OdooDirectDatabase:
    def __init__(self, settings: Settings):
        self.settings = settings
        if not settings.odoo_database_configured:
            raise RuntimeError("ODOO_DATABASE_URL or ODOO_DATABASE_NAME must be set for odoo_direct.")

    def import_farmer(self, payload: dict[str, Any], *, allow_updates: bool = True) -> DirectImportResult:
        _validate_farmer_payload(payload)
        with self._connect() as connection:
            try:
                with connection.cursor() as cursor:
                    helper = _Writer(cursor, self.settings)
                    from .household_import import HouseholdImporter

                    households = HouseholdImporter(helper)
                    households.lock_identities(payload)
                    partner_id = helper.find_existing_partner(payload)
                    created = partner_id is None
                    finalized_ack_id = (
                        helper.finalized_farmer_odk_ack_id(partner_id)
                        if partner_id is not None
                        else None
                    )
                    if _is_finalized_farmer_odk_ack_id(finalized_ack_id):
                        partner_name = helper.partner_name(partner_id) if partner_id is not None else None
                        connection.commit()
                        return DirectImportResult(
                            partner_id=partner_id,
                            partner_name=partner_name,
                            created=False,
                            skipped=True,
                            reason=(
                                "Farmer ODK ACK ID already has finalized format; "
                                f"import skipped for {finalized_ack_id}."
                            ),
                        )
                    if partner_id is not None and helper.partner_import_source(partner_id) == "odk":
                        partner_name = helper.partner_name(partner_id)
                        connection.commit()
                        return DirectImportResult(
                            partner_id=partner_id,
                            partner_name=partner_name,
                            created=False,
                            skipped=True,
                            reason="Existing partner matched with ODK import source; Mavuno update skipped.",
                        )
                    if partner_id is None:
                        partner_id = helper.create_partner(payload)
                    elif not allow_updates:
                        partner_name = helper.partner_name(partner_id)
                        connection.commit()
                        return DirectImportResult(
                            partner_id=partner_id,
                            partner_name=partner_name,
                            created=False,
                            skipped=True,
                            reason="Existing partner matched; updates are disabled by MAVUNO_IMPORT_ALLOW_UPDATES=false.",
                        )
                    else:
                        helper.update_partner(partner_id, payload, update_fields=_configured_update_fields(self.settings))

                    update_fields = None if created else _configured_update_fields(self.settings)
                    if _should_update_section(update_fields, "ids", "uid", "rid", "fan", "mavuno_farmer_id"):
                        helper.upsert_ids(partner_id, payload)
                    if _should_update_section(update_fields, "phones", "phone", "mobile", "phone_ids", "has_personal_phone"):
                        helper.upsert_phones(partner_id, payload)
                    if _should_update_section(update_fields, "land", "land_information_ids"):
                        helper.upsert_land(partner_id, payload.get("land_information_ids") or [], create_land_certificates=False)
                    if _should_update_section(update_fields, "crops", "crop_information_ids"):
                        helper.upsert_crops(partner_id, payload.get("crop_information_ids") or [])
                    if _should_update_section(update_fields, "livestock", "livestock_information_ids"):
                        helper.upsert_livestock(partner_id, payload.get("livestock_information_ids") or [])
                    if _should_update_section(
                        update_fields,
                        "many2many",
                        "hh_income_type",
                        "type_of_machinery",
                        "finance_accesses",
                        "crop_water_sources",
                        "livestock_water_sources",
                    ):
                        helper.replace_many2many(partner_id, payload)
                    helper.enqueue_farmer_id_generation(partner_id)
                    member_farmers = []
                    if _selection(payload.get("hh_is_household_head")) == "yes" and (
                        update_fields is None or _should_update_field(update_fields, "hh_is_household_head")
                    ):
                        member_farmers = households.ensure_household(partner_id, payload)

                    cursor.execute("SELECT name FROM res_partner WHERE id = %s", (partner_id,))
                    row = cursor.fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise

        return DirectImportResult(
            partner_id=partner_id, partner_name=row[0] if row else None,
            created=created, member_farmers=member_farmers,
        )

    def existing_land_certificate_land_ids(self, payload: dict[str, Any]) -> set[str]:
        payload = deepcopy(payload)
        _validate_farmer_payload(payload)
        land_ids = _payload_land_ids(payload)
        if not land_ids:
            return set()

        with self._connect() as connection:
            with connection.cursor() as cursor:
                helper = _Writer(cursor, self.settings)
                partner_id = helper.find_existing_partner(payload)
                if partner_id is None:
                    return set()
                cursor.execute(
                    """
                    SELECT land_id
                    FROM g2p_land_information
                    WHERE partner_id = %s
                      AND land_id = ANY(%s)
                      AND land_certificate IS NOT NULL
                    """,
                    (partner_id, land_ids),
                )
                return {row[0] for row in cursor.fetchall() if row[0]}

    def update_land_information(
        self,
        *,
        farm_id: str,
        national_id_fields: dict[str, Any],
        land_information_ids: list[dict[str, Any]],
    ) -> LandInformationUpdateResult:
        if not farm_id:
            raise ValueError("farm_id is required.")
        if not any(_clean_text(national_id_fields.get(identifier)) for identifier in ("uid", "rid", "fan")):
            raise ValueError("national_id must map to one of UID, RID, or FAN.")
        if not land_information_ids:
            raise ValueError("land_information must contain at least one item.")

        payload = {
            "mavuno_source_metadata": {"farm_id": farm_id},
            "uid": national_id_fields.get("uid"),
            "rid": national_id_fields.get("rid"),
            "fan": national_id_fields.get("fan"),
        }

        with self._connect() as connection:
            try:
                with connection.cursor() as cursor:
                    helper = _Writer(cursor, self.settings)
                    farm_partner_id = helper.find_partner_by_id_type("Mavuno Farmer ID", farm_id)
                    national_partner_id = helper.find_existing_partner(
                        {"uid": payload["uid"], "rid": payload["rid"], "fan": payload["fan"]}
                    )
                    if farm_partner_id and national_partner_id and farm_partner_id != national_partner_id:
                        raise ValueError(
                            "Mavuno Farmer ID and national_id matched different partners; land update skipped."
                        )
                    partner_id = farm_partner_id or national_partner_id
                    if partner_id is None:
                        return LandInformationUpdateResult(
                            partner_id=None,
                            partner_name=None,
                            status="failed",
                            reason="No matching farmer found by farm_id or national_id.",
                        )
                    partner_name = helper.partner_name(partner_id)
                    if helper.partner_import_source(partner_id) == "odk":
                        connection.commit()
                        return LandInformationUpdateResult(
                            partner_id=partner_id,
                            partner_name=partner_name,
                            status="skipped",
                            reason="Existing partner matched with ODK import source; land update skipped.",
                        )

                    helper.upsert_land(partner_id, land_information_ids, create_land_certificates=False)
                connection.commit()
            except Exception:
                connection.rollback()
                raise

        return LandInformationUpdateResult(
            partner_id=partner_id,
            partner_name=partner_name,
            status="success",
            land_records_processed=len(land_information_ids),
        )

    def attach_land_certificate_image(
        self,
        *,
        partner_id: int,
        land_id: str | None,
        certificate: dict[str, Any],
    ) -> ImageAttachmentResult:
        direct_write = self.settings.storage_file_direct_write_enabled
        if not direct_write and not self.settings.odoo_rpc_configured:
            raise RuntimeError("Odoo XML-RPC credentials are required to attach visible image files.")

        payload = {
            "land_certificate": certificate,
        }
        certificate_payload = _land_certificate_payload(payload)
        if not certificate_payload:
            raise ValueError("Image action does not contain fetched base64 certificate content.")
        if not land_id:
            raise ValueError("Land certificate image actions require a land_id target key.")

        with self._connect() as connection:
            try:
                with connection.cursor() as cursor:
                    helper = _Writer(cursor, self.settings)
                    if direct_write:
                        storage_file_id = helper.create_storage_file_direct(certificate_payload, partner_id)
                    else:
                        storage_file_id = helper.create_storage_file_via_rpc(certificate_payload, partner_id)
                    cursor.execute(
                        """
                        UPDATE g2p_land_information
                        SET land_certificate = %s,
                            certficate_provided = true,
                            write_date = %s
                        WHERE partner_id = %s
                          AND land_id = %s
                        RETURNING id
                        """,
                        (storage_file_id, datetime.utcnow(), partner_id, land_id),
                    )
                    row = cursor.fetchone()
                    if not row:
                        raise ValueError(f"No land information row found for partner_id={partner_id} land_id={land_id!r}.")
                connection.commit()
            except Exception:
                connection.rollback()
                raise

        return ImageAttachmentResult(storage_file_id=storage_file_id, land_information_id=row[0])

    def _connect(self):
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("psycopg is not installed. Install project dependencies first.") from exc

        return psycopg.connect(self.settings.odoo_database_url)


class OdooRpcClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._uid: int | None = None
        self._models = xmlrpc.client.ServerProxy(f"{settings.odoo_url}/xmlrpc/2/object", allow_none=True)

    def _authenticate(self) -> int:
        if self._uid is not None:
            return self._uid
        common = xmlrpc.client.ServerProxy(f"{self.settings.odoo_url}/xmlrpc/2/common", allow_none=True)
        uid = common.authenticate(
            self.settings.odoo_db,
            self.settings.odoo_username,
            self.settings.odoo_password,
            {},
        )
        if not uid:
            raise ValueError("Could not authenticate to Odoo XML-RPC with ODOO_USERNAME/ODOO_PASSWORD.")
        self._uid = uid
        return uid

    def execute_kw(self, model: str, method: str, args: list[Any], kwargs: dict[str, Any] | None = None) -> Any:
        return self._models.execute_kw(
            self.settings.odoo_db,
            self._authenticate(),
            self.settings.odoo_password,
            model,
            method,
            args,
            kwargs or {},
        )

    def create_storage_file(
        self,
        *,
        name: str,
        backend_id: int,
        data_base64: str,
        tag_id: int | None,
        registrant_id: int | None,
    ) -> int:
        values: dict[str, Any] = {
            "backend_id": backend_id,
            "name": name,
            "data": data_base64,
        }
        if tag_id:
            values["tags_ids"] = [(4, tag_id)]
        if registrant_id:
            values["registrant_id"] = registrant_id
        return self.execute_kw("storage.file", "create", [values])


class _Writer:
    def __init__(self, cursor, settings: Settings | None = None):
        self.cursor = cursor
        self.settings = settings
        self.odoo_rpc = OdooRpcClient(settings) if settings and settings.odoo_rpc_configured else None

    def find_existing_partner(self, payload: dict[str, Any]) -> int | None:
        candidates = [
            ("Mavuno Farmer ID", _mavuno_farm_id(payload)),
            ("UID", payload.get("uid")),
            ("RID", payload.get("rid")),
            ("FAN", payload.get("fan")),
        ]
        for id_type, value in candidates:
            if not value:
                continue
            partner_id = self.find_partner_by_id_type(id_type, value)
            if partner_id:
                return partner_id
        return None

    def find_partner_by_id_type(self, id_type: str, value: Any) -> int | None:
        if not value:
            return None
        self.cursor.execute(
            """
            SELECT reg.partner_id
            FROM g2p_reg_id reg
            JOIN g2p_id_type typ ON typ.id = reg.id_type
            WHERE typ.name = %s AND reg.value = %s
            ORDER BY reg.id
            LIMIT 1
            """,
            (id_type, value),
        )
        row = self.cursor.fetchone()
        return row[0] if row else None

    def finalized_farmer_odk_ack_id(self, partner_id: int) -> str | None:
        self.cursor.execute(
            """
            SELECT reg.value
            FROM g2p_reg_id reg
            JOIN g2p_id_type typ ON typ.id = reg.id_type
            WHERE reg.partner_id = %s
              AND typ.name = 'Farmer ODK ACK ID'
              AND reg.value ~ %s
            ORDER BY reg.id
            LIMIT 1
            """,
            (partner_id, _FINALIZED_FARMER_ODK_ACK_SQL_RE),
        )
        row = self.cursor.fetchone()
        return row[0] if row else None

    def partner_name(self, partner_id: int) -> str | None:
        self.cursor.execute("SELECT name FROM res_partner WHERE id = %s", (partner_id,))
        row = self.cursor.fetchone()
        return row[0] if row else None

    def partner_import_source(self, partner_id: int) -> str | None:
        self.cursor.execute(
            """
            SELECT src.code, src.name
            FROM res_partner partner
            LEFT JOIN g2p_import_source src ON src.id = partner.rec_import_source
            WHERE partner.id = %s
            """,
            (partner_id,),
        )
        row = self.cursor.fetchone()
        if not row:
            return None
        code, name = row
        # `name` may come back as jsonb (translated field, e.g. {"en_US": "..."}) or as plain text.
        if isinstance(name, dict):
            name = name.get("en_US") or next(iter(name.values()), None)
        value = code or name
        return value.lower() if value else None

    def create_partner(self, payload: dict[str, Any]) -> int:
        values = self._partner_values(payload)
        columns = list(values)
        placeholders = ["%s"] * len(columns)
        self.cursor.execute(
            f"""
            INSERT INTO res_partner ({", ".join(columns)})
            VALUES ({", ".join(placeholders)})
            RETURNING id
            """,
            [values[column] for column in columns],
        )
        partner_id = self.cursor.fetchone()[0]
        self.cursor.execute(
            "UPDATE res_partner SET commercial_partner_id = %s WHERE id = %s",
            (partner_id, partner_id),
        )
        return partner_id

    def update_partner(
        self,
        partner_id: int,
        payload: dict[str, Any],
        *,
        update_fields: set[str] | None = None,
    ) -> None:
        values = self._partner_values(payload)
        values.pop("create_date", None)
        values.pop("state", None)
        if update_fields is not None:
            values = {
                column: value
                for column, value in values.items()
                if _should_update_field(update_fields, column)
            }
        values = {column: value for column, value in values.items() if _has_value(value)}
        if not values:
            return
        values["write_date"] = datetime.utcnow()
        assignments = [f"{column} = %s" for column in values]
        self.cursor.execute(
            f"UPDATE res_partner SET {', '.join(assignments)} WHERE id = %s",
            [values[column] for column in values] + [partner_id],
        )

    def _partner_values(self, payload: dict[str, Any]) -> dict[str, Any]:
        coordinates = (payload.get("farmer_location") or {}).get("coordinates") or []
        longitude = coordinates[0] if len(coordinates) >= 2 else None
        latitude = coordinates[1] if len(coordinates) >= 2 else None
        birthdate, birthdate_ec = _birthdate_values(payload)
        name = _clean_text(payload.get("name")) or _compose_name(payload)
        now = datetime.utcnow()

        region_id = self._resolve_required_location("g2p_region", "region", payload.get("region"))
        zone_id = self._resolve_required_location(
            "g2p_zone", "zone", payload.get("zone"), parent_column="region", parent_id=region_id
        )
        woreda_id = self._resolve_required_location(
            "g2p_woreda", "woreda", payload.get("woreda"), parent_column="zone", parent_id=zone_id
        )
        kebele_id = self._resolve_required_location(
            "g2p_kebele", "kebele", payload.get("kebele"), parent_column="woreda", parent_id=woreda_id
        )

        gender_value = _selection(payload.get("gender"))
        if not gender_value or not self._gender_value_exists(gender_value):
            raise ValueError(f"gender is required and must be a valid gender_type value: {payload.get('gender')!r}")

        return {
            "company_id": self._default_company_id(),
            "name": name,
            "complete_name": name,
            "given_name": _clean_text(payload.get("given_name")),
            "family_name": _clean_text(payload.get("family_name")),
            "gf_name_eng": _clean_text(payload.get("gf_name_eng")),
            "first_name_amh": _clean_text(payload.get("first_name_amh")),
            "family_name_amh": _clean_text(payload.get("family_name_amh")),
            "gf_name_amh": _clean_text(payload.get("gf_name_amh")),
            "first_name_other": _clean_text(payload.get("first_name_other")),
            "family_name_other": _clean_text(payload.get("family_name_other")),
            "gf_name_other": _clean_text(payload.get("gf_name_other")),
            "gender": gender_value,
            "birthdate": birthdate,
            "birthdate_ec": birthdate_ec,
            "age_int": _to_int(payload.get("age")),
            "email": _clean_text(payload.get("email")),
            "phone": _primary_phone(payload),
            "mobile": _primary_phone(payload),
            "is_registrant": True,
            "is_group": False,
            "is_company": False,
            "active": True,
            "state": "draft",
            "registration_date": date.today(),
            "is_farmer": _selection(payload.get("is_farmer")) or "yes",
            "hh_is_household_head": _selection(payload.get("hh_is_household_head")),
            "has_national_id": _selection(payload.get("has_national_id")),
            "has_personal_phone": _selection(payload.get("has_personal_phone")),
            "is_disabled": _selection(payload.get("is_disabled")),
            "is_psnp_user": _to_bool(payload.get("is_psnp_user")),
            "farming_type": _selection(payload.get("farming_type")),
            "martial_status": _selection(payload.get("martial_status")),
            "education": _normalize_education(payload.get("education")),
            "size_of_family": _to_int(payload.get("size_of_family")),
            "number_of_children_in_family": _to_int(payload.get("number_of_children_in_family")),
            "number_of_males_in_family": _to_int(payload.get("number_of_males_in_family")),
            "number_of_females_in_family": _to_int(payload.get("number_of_females_in_family")),
            "region": region_id,
            "zone": zone_id,
            "woreda": woreda_id,
            "kebele": kebele_id,
            "\"primary_Language\"": self._resolve_lookup("g2p_lang", payload.get("primary_Language")),
            "rec_import_source": self._resolve_import_source(IMPORT_SOURCE_CODE),
            "primary_cooperatives": self._resolve_lookup("g2p_primary_cooperative", payload.get("primary_cooperatives")),
            "cooperative_unions": self._resolve_lookup("g2p_cooperative_union", payload.get("cooperative_unions")),
            "primary_commodity": self._resolve_lookup("g2p_primary_commodity", payload.get("primary_commodity")),
            "do_you_use_fertilizer": _selection(payload.get("do_you_use_fertilizer")),
            "do_you_use_pesticide": _selection(payload.get("do_you_use_pesticide")),
            "do_you_use_insecticide": _selection(payload.get("do_you_use_insecticide")),
            "do_you_use_improved_seed": _selection(payload.get("do_you_use_improved_seed")),
            "access_to_machinery": _selection(payload.get("access_to_machinery")),
            "has_finance_access": _selection(payload.get("has_finance_access")),
            "partner_longitude": longitude,
            "partner_latitude": latitude,
            "enumerator_id": self._get_or_create_enumerator(payload),
            "additional_g2p_info": _jsonb(_additional_info(payload)),
            "source": None,
            "create_date": now,
            "write_date": now,
        }

    def upsert_ids(self, partner_id: int, payload: dict[str, Any]) -> None:
        ids = [
            ("Mavuno Farmer ID", _mavuno_farm_id(payload)),
            ("UID", payload.get("uid")),
            ("RID", payload.get("rid")),
            ("FAN", payload.get("fan")),
        ]
        for type_name, value in ids:
            if not value:
                continue
            type_id = self._id_type(type_name)
            self.cursor.execute(
                """
                INSERT INTO g2p_reg_id (partner_id, id_type, value, status, create_date, write_date)
                SELECT %s, %s, %s, 'valid', %s, %s
                WHERE NOT EXISTS (
                    SELECT 1 FROM g2p_reg_id
                    WHERE partner_id = %s AND id_type = %s AND value = %s
                )
                """,
                (partner_id, type_id, value, datetime.utcnow(), datetime.utcnow(), partner_id, type_id, value),
            )

    def upsert_phones(self, partner_id: int, payload: dict[str, Any]) -> None:
        country_id = self._country_id("ET")
        for phone in payload.get("phone_ids") or []:
            phone_no = _normalize_phone(phone.get("phone_no"))
            phone_type = _selection(phone.get("phone_type")) or "primary"
            if not phone_no:
                continue
            self.cursor.execute(
                """
                INSERT INTO g2p_phone_number (
                    partner_id, phone_no, phone_sanitized, phone_type, country_id, create_date, write_date
                )
                SELECT %s, %s, %s, %s, %s, %s, %s
                WHERE NOT EXISTS (
                    SELECT 1 FROM g2p_phone_number
                    WHERE partner_id = %s AND phone_no = %s AND phone_type = %s
                )
                """,
                (
                    partner_id,
                    f"+{phone_no}",
                    phone_no,
                    phone_type,
                    country_id,
                    datetime.utcnow(),
                    datetime.utcnow(),
                    partner_id,
                    f"+{phone_no}",
                    phone_type,
                ),
            )

    def enqueue_farmer_id_generation(self, partner_id: int) -> None:
        payload = {"registrant_id": partner_id}
        self.cursor.execute(
            """
            SELECT id
            FROM g2p_que_background_task
            WHERE worker_type = %s
              AND (
                worker_payload::text ILIKE %s
                OR worker_payload::text ILIKE %s
              )
            LIMIT 1
            """,
            (
                "id_generation_request_worker",
                f'%"registrant_id": {partner_id}%',
                f'%"registrant_id":{partner_id}%',
            ),
        )
        if self.cursor.fetchone():
            return
        now = datetime.utcnow()
        self.cursor.execute(
            """
            INSERT INTO g2p_que_background_task (
                number_of_attempts,
                worker_type,
                worker_payload,
                task_status,
                queued_datetime,
                create_date,
                write_date
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (0, "id_generation_request_worker", _jsonb(payload), "PENDING", now, now, now),
        )

    def upsert_land(self, partner_id: int, items: list[dict[str, Any]], *, create_land_certificates: bool = True) -> None:
        partner_woreda_id = self._partner_woreda_id(partner_id) if items else None
        for item in items:
            land_id = item.get("land_id") or item.get("hh_member_land_id")
            land_certificate_id = (
                self._create_storage_file(_land_certificate_payload(item), partner_id) if create_land_certificates else None
            )
            incoming_ownership = item.get("land_ownership") or item.get("hh_member_land_ownership")
            # Explicit None check: a relaxed-validation area of 0 must not fall through to the member key.
            incoming_total_area = item.get("total_land_area")
            if incoming_total_area is None:
                incoming_total_area = item.get("hh_member_total_land_area")
            incoming_kebele = item.get("land_kebele") or item.get("hh_member_land_kebele")
            land_kebele_id = None
            if _has_value(incoming_kebele):
                if partner_woreda_id is not None:
                    land_kebele_id = self._resolve_lookup(
                        "g2p_kebele", incoming_kebele, parent_column="woreda", parent_id=partner_woreda_id
                    )
                    if land_kebele_id is None:
                        raise ValueError(
                            f"land_kebele {incoming_kebele!r} does not belong to the farmer's registered woreda."
                        )
                else:
                    land_kebele_id = self._resolve_lookup("g2p_kebele", incoming_kebele)
            values = {
                "ownership_type": _normalize_land_ownership(incoming_ownership) if _has_value(incoming_ownership) else None,
                "total_land_area": _to_decimal(incoming_total_area),
                "land_kebele": land_kebele_id,
                "land_id": land_id,
                "land_certificate": land_certificate_id,
                "certficate_provided": _land_certificate_provided(item),
                "integration_status": _land_integration_status(item),
            }
            if land_id:
                update_values = {
                    column: value
                    for column, value in values.items()
                    if column != "land_id" and _has_value(value)
                }
                if update_values:
                    update_values["write_date"] = datetime.utcnow()
                    assignments = [f"{column} = %s" for column in update_values]
                    self.cursor.execute(
                        f"""
                        UPDATE g2p_land_information
                        SET {", ".join(assignments)}
                        WHERE partner_id = %s AND land_id = %s
                        """,
                        [update_values[column] for column in update_values] + [partner_id, land_id],
                    )
                else:
                    self.cursor.execute(
                        """
                        UPDATE g2p_land_information
                        SET write_date = write_date
                        WHERE partner_id = %s AND land_id = %s
                        """,
                        (partner_id, land_id),
                    )
                if self.cursor.rowcount:
                    continue
            insert_values = {
                "ownership_type": values["ownership_type"] or "owner",
                "total_land_area": values["total_land_area"] if values["total_land_area"] is not None else Decimal("0"),
                "land_kebele": values["land_kebele"],
                "land_certificate": values["land_certificate"],
                "certficate_provided": values["certficate_provided"],
                "integration_status": values["integration_status"],
            }
            self.cursor.execute(
                """
                INSERT INTO g2p_land_information (
                    partner_id,
                    ownership_type,
                    total_land_area,
                    land_kebele,
                    land_id,
                    land_certificate,
                    certficate_provided,
                    integration_status,
                    create_date,
                    write_date
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    partner_id,
                    insert_values["ownership_type"],
                    insert_values["total_land_area"],
                    insert_values["land_kebele"],
                    land_id,
                    insert_values["land_certificate"],
                    insert_values["certficate_provided"],
                    insert_values["integration_status"],
                    datetime.utcnow(),
                    datetime.utcnow(),
                ),
            )

    def _create_storage_file(self, certificate: dict[str, Any] | None, partner_id: int) -> int | None:
        if not certificate:
            return None

        content = _clean_base64(certificate.get("content") or certificate.get("data_base64"))
        filename = _clean_text(certificate.get("filename")) or "land_certificate"
        content_type = _clean_text(certificate.get("content_type")) or _guess_content_type(filename)
        decoded = _decode_base64(content) if content else b""
        now = datetime.utcnow()
        backend_id = self._default_storage_backend_id()
        checksum = hashlib.sha1(decoded).hexdigest() if decoded else None

        if content and self.odoo_rpc:
            try:
                storage_file_id = self.odoo_rpc.create_storage_file(
                    name=filename,
                    backend_id=backend_id,
                    data_base64=content,
                    tag_id=self._document_tag("Land Certificate"),
                    registrant_id=partner_id,
                )
                return storage_file_id
            except Exception:
                logger.warning(
                    "Falling back to direct DB storage.file creation after Odoo XML-RPC failed.",
                    exc_info=True,
                )

        self.cursor.execute(
            """
            INSERT INTO storage_file (
                backend_id,
                company_id,
                registrant_id,
                name,
                filename,
                extension,
                mimetype,
                file_size,
                human_file_size,
                checksum,
                active,
                to_delete,
                create_date,
                write_date
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, false, %s, %s)
            RETURNING id
            """,
            (
                backend_id,
                self._default_company_id(),
                partner_id,
                filename,
                filename,
                _file_extension(filename, content_type),
                content_type,
                len(decoded) if decoded else None,
                _human_file_size(len(decoded)) if decoded else None,
                checksum,
                now,
                now,
            ),
        )
        storage_file_id = self.cursor.fetchone()[0]
        if decoded:
            self._attach_storage_file_data(
                storage_file_id,
                filename=filename,
                content_type=content_type,
                decoded=decoded,
                checksum=checksum,
            )
        self._tag_storage_file(storage_file_id)
        return storage_file_id

    def create_storage_file_via_rpc(self, certificate: dict[str, Any], partner_id: int) -> int:
        if not self.odoo_rpc:
            raise RuntimeError("Odoo XML-RPC is not configured.")

        content = _clean_base64(certificate.get("content") or certificate.get("data_base64"))
        if not content:
            raise ValueError("Image action does not contain base64 content.")

        filename = _clean_text(certificate.get("filename")) or "land_certificate"
        return self.odoo_rpc.create_storage_file(
            name=filename,
            backend_id=self._default_storage_backend_id(),
            data_base64=content,
            tag_id=self._document_tag("Land Certificate"),
            registrant_id=partner_id,
        )

    def _storage_backend_config(self) -> dict[str, Any]:
        self.cursor.execute(
            """
            SELECT id, server_env_defaults
            FROM storage_backend
            ORDER BY id
            LIMIT 1
            """
        )
        row = self.cursor.fetchone()
        if not row:
            raise ValueError("No storage_backend row exists; cannot create storage_file directly.")
        backend_id, raw_env_defaults = row
        try:
            env_defaults = json.loads(raw_env_defaults) if raw_env_defaults else {}
        except (TypeError, ValueError) as exc:
            raise ValueError(f"storage_backend.server_env_defaults is not valid JSON: {raw_env_defaults!r}") from exc
        return {
            "id": backend_id,
            "backend_type": env_defaults.get("x_backend_type_env_default"),
            "filename_strategy": env_defaults.get("x_filename_strategy_env_default") or "name_with_id",
            "mimetype_strategy": env_defaults.get("x_mimetype_strategy_env_default") or "from_data",
            "aws_host": env_defaults.get("x_aws_host_env_default"),
            "aws_bucket": env_defaults.get("x_aws_bucket_env_default"),
            "aws_access_key_id": env_defaults.get("x_aws_access_key_id_env_default"),
            "aws_secret_access_key": env_defaults.get("x_aws_secret_access_key_env_default"),
            "aws_region": env_defaults.get("x_aws_region_env_default"),
            "aws_other_region": env_defaults.get("x_aws_other_region_env_default"),
        }

    def _upload_to_minio(self, backend: dict[str, Any], relative_path: str, data: bytes, mimetype: str) -> None:
        import boto3
        from botocore.client import Config as BotoConfig

        region = backend["aws_other_region"] if backend["aws_region"] == "other" else backend["aws_region"]
        client = boto3.client(
            "s3",
            endpoint_url=backend["aws_host"],
            aws_access_key_id=backend["aws_access_key_id"],
            aws_secret_access_key=backend["aws_secret_access_key"],
            region_name=region or None,
            config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "path"}),
        )
        client.put_object(
            Bucket=backend["aws_bucket"],
            Key=relative_path,
            Body=data,
            ContentType=mimetype,
        )

    def _write_to_filesystem_backend(self, relative_path: str, data: bytes) -> None:
        # Mirrors storage_backend's filesystem.adapter: <ir.attachment filestore>/storage/<relative_path>.
        self.cursor.execute("SELECT current_database()")
        db_name = self.cursor.fetchone()[0]
        root = (Path(self.settings.odoo_filestore_root).expanduser().resolve() / db_name / "storage")
        full_path = (root / relative_path).resolve()
        if full_path != root and root not in full_path.parents:
            raise ValueError(f"Computed storage path escapes the filestore root: {relative_path}")
        full_path.parent.mkdir(parents=True, exist_ok=True)
        full_path.write_bytes(data)

    def create_storage_file_direct(self, certificate: dict[str, Any], partner_id: int) -> int:
        content = _clean_base64(certificate.get("content") or certificate.get("data_base64"))
        if not content:
            raise ValueError("Image action does not contain base64 content.")
        decoded = _decode_base64(content)

        backend = self._storage_backend_config()
        if backend["backend_type"] not in ("amazon_s3", "filesystem"):
            raise RuntimeError(
                "storage_backend.backend_type is "
                f"{backend['backend_type']!r}; the direct-write path only supports "
                "'amazon_s3' and 'filesystem'."
            )

        name = _clean_text(certificate.get("filename")) or "land_certificate"
        filename, extension = os.path.splitext(name)
        extension = extension.lstrip(".")

        if backend["mimetype_strategy"] == "from_file_name":
            mimetype = _guess_content_type(name)
        else:
            mimetype = _guess_mimetype_from_bytes(decoded) or _guess_content_type(name)

        checksum = hashlib.sha1(decoded).hexdigest()
        file_size = len(decoded)
        now = datetime.utcnow()

        self.cursor.execute(
            """
            INSERT INTO storage_file (
                backend_id, company_id, registrant_id, name, filename, extension,
                mimetype, file_size, human_file_size, checksum, verified_by, active, to_delete,
                create_date, write_date
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, false, %s, %s)
            RETURNING id
            """,
            (
                backend["id"],
                self._default_company_id(),
                partner_id,
                name,
                filename,
                extension or None,
                mimetype,
                file_size,
                _human_file_size(file_size),
                checksum,
                self._default_verified_by_id(),
                now,
                now,
            ),
        )
        storage_file_id = self.cursor.fetchone()[0]

        slug = _slugify(f"{filename}-{storage_file_id}") + (f".{extension}" if extension else "")
        if backend["filename_strategy"] == "hash":
            relative_path = f"{checksum[:2]}/{checksum}"
        else:
            relative_path = slug

        if backend["backend_type"] == "amazon_s3":
            self._upload_to_minio(backend, relative_path, decoded, mimetype)
        else:
            self._write_to_filesystem_backend(relative_path, decoded)

        self.cursor.execute(
            "UPDATE storage_file SET slug = %s, relative_path = %s WHERE id = %s",
            (slug, relative_path, storage_file_id),
        )

        self._tag_storage_file(storage_file_id)
        return storage_file_id

    def _attach_storage_file_data(
        self,
        storage_file_id: int,
        *,
        filename: str,
        content_type: str,
        decoded: bytes,
        checksum: str,
    ) -> None:
        self.cursor.execute(
            """
            INSERT INTO ir_attachment (
                name,
                res_model,
                res_id,
                res_field,
                type,
                db_datas,
                file_size,
                checksum,
                mimetype,
                company_id,
                create_date,
                write_date
            )
            VALUES (%s, 'storage.file', %s, 'data', 'binary', %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                filename,
                storage_file_id,
                decoded,
                len(decoded),
                checksum,
                content_type,
                self._default_company_id(),
                datetime.utcnow(),
                datetime.utcnow(),
            ),
        )

    def _tag_storage_file(self, storage_file_id: int) -> None:
        tag_id = self._document_tag("Land Certificate")
        if not tag_id:
            return
        self.cursor.execute(
            """
            INSERT INTO g2p_document_tag_storage_file_rel (storage_file_id, g2p_document_tag_id)
            SELECT %s, %s
            WHERE NOT EXISTS (
                SELECT 1 FROM g2p_document_tag_storage_file_rel
                WHERE storage_file_id = %s AND g2p_document_tag_id = %s
            )
            """,
            (storage_file_id, tag_id, storage_file_id, tag_id),
        )

    def _document_tag(self, name: str) -> int | None:
        self.cursor.execute("SELECT id FROM g2p_document_tag WHERE lower(name) = lower(%s) LIMIT 1", (name,))
        row = self.cursor.fetchone()
        return row[0] if row else None

    def upsert_crops(self, partner_id: int, items: list[dict[str, Any]]) -> None:
        for item in items:
            crop_id = self._resolve_lookup("g2p_crop", item.get("crop_name") or item.get("hh_member_crop_name"), required=True)
            collected_gc = _parse_date(item.get("crop_date") or item.get("hh_member_crop_date"))
            self.cursor.execute(
                """
                INSERT INTO g2p_crop_information (partner_id, crop, collected_gc, create_date, write_date)
                SELECT %s, %s, %s, %s, %s
                WHERE NOT EXISTS (
                    SELECT 1 FROM g2p_crop_information WHERE partner_id = %s AND crop = %s
                )
                """,
                (partner_id, crop_id, collected_gc, datetime.utcnow(), datetime.utcnow(), partner_id, crop_id),
            )
            if self.cursor.rowcount == 0:
                self.cursor.execute(
                    """
                    UPDATE g2p_crop_information
                    SET collected_gc = COALESCE(%s, collected_gc), write_date = %s
                    WHERE partner_id = %s AND crop = %s
                    """,
                    (collected_gc, datetime.utcnow(), partner_id, crop_id),
                )

    def upsert_livestock(self, partner_id: int, items: list[dict[str, Any]]) -> None:
        for item in items:
            livestock_type = self._resolve_lookup(
                "g2p_livestock_type",
                item.get("animal") or item.get("hh_member_animal"),
                required=True,
            )
            count = _to_int(item.get("num_animals") or item.get("hh_member_num_animals"))
            self.cursor.execute(
                """
                INSERT INTO g2p_livestock_information (
                    partner_id, livestock_type, number_of_livestock, create_date, write_date
                )
                SELECT %s, %s, %s, %s, %s
                WHERE NOT EXISTS (
                    SELECT 1 FROM g2p_livestock_information
                    WHERE partner_id = %s AND livestock_type = %s
                )
                """,
                (
                    partner_id,
                    livestock_type,
                    count if count is not None else 0,
                    datetime.utcnow(),
                    datetime.utcnow(),
                    partner_id,
                    livestock_type,
                ),
            )
            if self.cursor.rowcount == 0:
                if count is not None:
                    self.cursor.execute(
                        """
                        UPDATE g2p_livestock_information
                        SET number_of_livestock = %s, write_date = %s
                        WHERE partner_id = %s AND livestock_type = %s
                        """,
                        (count, datetime.utcnow(), partner_id, livestock_type),
                    )

    def replace_many2many(self, partner_id: int, payload: dict[str, Any]) -> None:
        mappings = [
            ("hh_income_type", "g2p_hh_income", "g2p_hh_income_res_partner_rel", "g2p_hh_income_id", True),
            ("type_of_machinery", "g2p_machinery", "g2p_machinery_res_partner_rel", "g2p_machinery_id", False),
            (
                "finance_accesses",
                "g2p_finance_access",
                "g2p_finance_access_res_partner_rel",
                "g2p_finance_access_id",
                False,
            ),
        ]
        for payload_key, lookup_table, rel_table, rel_column, required in mappings:
            if not _has_value(payload.get(payload_key)):
                if required:
                    raise ValueError(f"Farmer payload must include {payload_key}.")
                continue
            ids = [
                self._resolve_lookup(lookup_table, value, required=required)
                for value in _split_codes(payload.get(payload_key))
            ]
            ids = [value for value in ids if value]
            self.cursor.execute(f"DELETE FROM {rel_table} WHERE res_partner_id = %s", (partner_id,))
            for lookup_id in ids:
                self.cursor.execute(
                    f"INSERT INTO {rel_table} (res_partner_id, {rel_column}) VALUES (%s, %s)",
                    (partner_id, lookup_id),
                )

        if _has_value(payload.get("crop_water_sources")):
            self._replace_water_sources(partner_id, payload.get("crop_water_sources"), "crop_water", "crop_water_source_rel")
        if _has_value(payload.get("livestock_water_sources")):
            self._replace_water_sources(partner_id, payload.get("livestock_water_sources"), "livestock_water", "livestock_water_source_rel")

    def _replace_water_sources(self, partner_id: int, values: Any, rel_table: str, partner_column: str) -> None:
        ids = [self._resolve_lookup("g2p_water_source", value) for value in _split_codes(values)]
        ids = [value for value in ids if value]
        self.cursor.execute(f"DELETE FROM {rel_table} WHERE {partner_column} = %s", (partner_id,))
        for lookup_id in ids:
            self.cursor.execute(
                f"INSERT INTO {rel_table} ({partner_column}, g2p_water_source_id) VALUES (%s, %s)",
                (partner_id, lookup_id),
            )

    def _resolve_lookup(
        self,
        table: str,
        value: Any,
        *,
        required: bool = False,
        parent_column: str | None = None,
        parent_id: int | None = None,
    ) -> int | None:
        value = _clean_text(value)
        if not value:
            if required:
                raise ValueError(f"Missing required lookup value for {table}")
            return None
        if parent_column is None:
            self.cursor.execute(
                f"""
                SELECT id FROM {table}
                WHERE lower(code) = lower(%s) OR lower(name::text) = lower(%s)
                ORDER BY CASE WHEN lower(code) = lower(%s) THEN 0 ELSE 1 END, id
                LIMIT 1
                """,
                (value, value, value),
            )
        else:
            self.cursor.execute(
                f"""
                SELECT id FROM {table}
                WHERE (lower(code) = lower(%s) OR lower(name::text) = lower(%s))
                  AND {parent_column} = %s
                ORDER BY CASE WHEN lower(code) = lower(%s) THEN 0 ELSE 1 END, id
                LIMIT 1
                """,
                (value, value, parent_id, value),
            )
        row = self.cursor.fetchone()
        if row:
            return row[0]
        if table in _LOCATION_TABLES and re.fullmatch(r"(?:ET)?[0-9]+", value, re.IGNORECASE):
            # Only relax numeric location codes after the original code/name lookup fails.
            normalized_code = re.sub(r"^ET", "", value, flags=re.IGNORECASE).lstrip("0") or "0"
            parent_filter = f"AND {parent_column} = %s" if parent_column is not None else ""
            params = (normalized_code, parent_id) if parent_column is not None else (normalized_code,)
            self.cursor.execute(
                f"""
                SELECT id FROM {table}
                WHERE btrim(code) ~* '^(ET)?[0-9]+$'
                  AND COALESCE(NULLIF(ltrim(regexp_replace(upper(btrim(code)), '^ET', ''), '0'), ''), '0') = %s
                  {parent_filter}
                ORDER BY id
                LIMIT 2
                """,
                params,
            )
            matches = self.cursor.fetchall()
            if len(matches) > 1:
                raise ValueError(f"Ambiguous location code for {table}: {value} (multiple normalized matches)")
            if matches:
                return matches[0][0]
        if required:
            raise ValueError(f"Could not resolve {table} lookup value: {value}")
        return None

    def _resolve_required_location(
        self,
        table: str,
        field_name: str,
        value: Any,
        *,
        parent_column: str | None = None,
        parent_id: int | None = None,
    ) -> int:
        value = _clean_text(value)
        if not value:
            raise ValueError(f"Missing required location value: {field_name}")
        lookup_id = self._resolve_lookup(table, value, parent_column=parent_column, parent_id=parent_id)
        if lookup_id is None:
            if parent_column is not None:
                raise ValueError(
                    f"Location match not found for {field_name}: {value} "
                    f"(does not belong to the resolved parent location)"
                )
            raise ValueError(f"Location match not found for {field_name}: {value}")
        return lookup_id

    def _resolve_import_source(self, code: str) -> int | None:
        self.cursor.execute(
            """
            SELECT id FROM g2p_import_source
            WHERE lower(code) = lower(%s)
            ORDER BY id
            LIMIT 1
            """,
            (code,),
        )
        row = self.cursor.fetchone()
        return row[0] if row else None

    def _id_type(self, name: str) -> int:
        self.cursor.execute("SELECT id FROM g2p_id_type WHERE name = %s LIMIT 1", (name,))
        row = self.cursor.fetchone()
        if not row:
            raise ValueError(f"Missing Odoo ID type: {name}")
        return row[0]

    def _country_id(self, code: str) -> int | None:
        self.cursor.execute("SELECT id FROM res_country WHERE code = %s LIMIT 1", (code,))
        row = self.cursor.fetchone()
        return row[0] if row else None

    def _default_company_id(self) -> int:
        self.cursor.execute("SELECT id FROM res_company ORDER BY id LIMIT 1")
        row = self.cursor.fetchone()
        if not row:
            raise ValueError("No res_company row exists; cannot create res_partner directly.")
        return row[0]

    def _default_verified_by_id(self) -> int:
        self.cursor.execute("SELECT id FROM res_users WHERE login = 'admin' LIMIT 1")
        row = self.cursor.fetchone()
        if not row:
            raise ValueError("No res_users row with login='admin' exists; cannot set storage_file.verified_by.")
        return row[0]

    def _gender_value_exists(self, value: str) -> bool:
        self.cursor.execute("SELECT id FROM gender_type WHERE lower(value) = lower(%s) LIMIT 1", (value,))
        return self.cursor.fetchone() is not None

    def _partner_woreda_id(self, partner_id: int) -> int | None:
        self.cursor.execute("SELECT woreda FROM res_partner WHERE id = %s", (partner_id,))
        row = self.cursor.fetchone()
        return row[0] if row else None

    def _default_storage_backend_id(self) -> int:
        self.cursor.execute("SELECT id FROM storage_backend ORDER BY id LIMIT 1")
        row = self.cursor.fetchone()
        if not row:
            raise ValueError("No storage_backend row exists; cannot create storage_file directly.")
        return row[0]

    def _get_or_create_enumerator(self, payload: dict[str, Any]) -> int | None:
        name = _clean_text(payload.get("data_enumerator_name"))
        user_id = _clean_text(payload.get("data_enumerator_odk_id"))
        if not name and not user_id:
            return None
        self.cursor.execute(
            """
            SELECT id FROM g2p_enumerator
            WHERE COALESCE(enumerator_user_id, '') = COALESCE(%s, '')
              AND COALESCE(name, '') = COALESCE(%s, '')
            ORDER BY id
            LIMIT 1
            """,
            (user_id, name),
        )
        row = self.cursor.fetchone()
        if row:
            return row[0]
        self.cursor.execute(
            """
            INSERT INTO g2p_enumerator (name, enumerator_user_id, data_collection_date, create_date, write_date)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id
            """,
            (name, user_id, _parse_date(payload.get("odk_submission_date") or payload.get("submission_time")), datetime.utcnow(), datetime.utcnow()),
        )
        return self.cursor.fetchone()[0]


def _validate_farmer_payload(payload: dict[str, Any], *, require_mavuno_id: bool = True) -> None:
    if require_mavuno_id and not _mavuno_farm_id(payload):
        raise ValueError("Farmer payload must include Mavuno Farmer ID in mavuno_source_metadata.farm_id.")
    if not _clean_text(payload.get("data_enumerator_name")):
        raise ValueError("Farmer payload must include data_enumerator_name.")
    collection_date = payload.get("odk_submission_date") or payload.get("submission_time")
    if not _clean_text(collection_date):
        raise ValueError("Farmer payload must include data collection date in odk_submission_date or submission_time.")
    if _parse_date(collection_date) is None:
        raise ValueError(f"Data collection date must be a valid ISO date/datetime: {collection_date}")
    if (
        not _clean_text(payload.get("given_name"))
        or not _clean_text(payload.get("family_name"))
        or not _clean_text(payload.get("gf_name_eng"))
    ):
        raise ValueError("Farmer payload must include given_name, family_name, and gf_name_eng.")
    uid = payload.get("uid")
    rid = payload.get("rid")
    if uid and not _UID_RE.match(str(uid)):
        formatted = _format_uid(uid)
        if not formatted:
            raise ValueError(f"UID must match 0000 0000 0000: {uid}")
        payload["uid"] = formatted
    if rid and not _RID_RE.match(str(rid)):
        raise ValueError(f"RID must be exactly 29 digits: {rid}")
    phones = [phone for phone in payload.get("phone_ids") or [] if isinstance(phone, dict)]
    if not any(_clean_text(phone.get("phone_no")) for phone in phones):
        raise ValueError("Farmer payload must include at least one phone number in phone_ids.")
    for phone in phones:
        if phone.get("phone_no") and not phone.get("phone_type"):
            raise ValueError("Every phone row must include phone_type.")
    if not any(_clean_text(payload.get(identifier)) for identifier in ("uid", "rid", "fan")):
        raise ValueError("Farmer payload must include at least one national identifier: UID, RID, or FAN.")
    fan = payload.get("fan")
    if fan and not _FAN_RE.match(str(fan)):
        raise ValueError(f"FAN must be exactly 16 digits: {fan}")

    for field_name in ("given_name", "family_name", "gf_name_eng"):
        if not _is_valid_name_part(payload.get(field_name)):
            raise ValueError(
                f"{field_name} must be more than 1 character and contain only letters, "
                "spaces, hyphens, or apostrophes."
            )

    if not any(
        phone.get("phone_type") in ("primary", "other") and _PHONE_RE.match(str(phone.get("phone_no") or ""))
        for phone in phones
    ):
        raise ValueError(
            "Farmer payload must include at least one primary or other phone number "
            "matching (+)251[7|9]XXXXXXXX."
        )

    if not _clean_text(payload.get("gender")):
        raise ValueError("Farmer payload must include gender.")

    if _selection(payload.get("hh_is_household_head")) not in _YES_NO_VALUES:
        raise ValueError("Farmer payload must include hh_is_household_head as yes or no.")

    farming_type = _selection(payload.get("farming_type"))
    if farming_type not in _FARMING_TYPE_VALUES:
        raise ValueError(
            f"farming_type must be one of {sorted(_FARMING_TYPE_VALUES)}: {payload.get('farming_type')!r}"
        )

    education = payload.get("education")
    if not education or _normalize_education(education) not in _EDUCATION_VALUES:
        raise ValueError(f"education is required and must be one of {sorted(_EDUCATION_VALUES)}: {education!r}")

    marital_status = payload.get("martial_status")
    if not marital_status or _selection(marital_status) not in _MARITAL_STATUS_VALUES:
        raise ValueError(
            f"martial_status is required and must be one of {sorted(_MARITAL_STATUS_VALUES)}: {marital_status!r}"
        )

    psnp_raw = payload.get("is_psnp_user")
    if _to_bool(psnp_raw) is None:
        raise ValueError(f"is_psnp_user is required and must be a valid yes/no value: {psnp_raw!r}")

    if not _has_value(payload.get("hh_income_type")):
        raise ValueError("Farmer payload must include hh_income_type.")

    for field_name in (
        "size_of_family",
        "number_of_males_in_family",
        "number_of_females_in_family",
        "number_of_children_in_family",
    ):
        raw_value = payload.get(field_name)
        value = _to_int(raw_value)
        if raw_value in (None, "") or value is None:
            raise ValueError(f"Farmer payload must include {field_name} as a whole number.")
        if value < 0:
            raise ValueError(f"{field_name} must not be negative: {value}")

    raw_age = payload.get("age")
    age = _to_int(raw_age)
    if raw_age not in (None, "") and age is None:
        raise ValueError(f"age must be a whole number: {raw_age!r}")
    if age is not None and not (15 <= age <= 100):
        raise ValueError(f"age must be between 15 and 100 inclusive: {age}")

    if age is None and not any(_clean_text(payload.get(field)) for field in ("birthdate", "birthdate_ec")):
        raise ValueError("Farmer payload must include birthdate, birthdate_ec, or age.")

    primary_language = _selection(payload.get("primary_Language"))
    if not primary_language:
        raise ValueError("Farmer payload must include primary_Language.")
    local_name_fields = (
        ("first_name_amh", "family_name_amh", "gf_name_amh")
        if primary_language == "am"
        else ("first_name_other", "family_name_other", "gf_name_other")
    )
    for field_name in local_name_fields:
        if not _is_valid_name_part(payload.get(field_name)):
            raise ValueError(
                f"{field_name} is required and must be a valid name when primary_Language is "
                f"{payload.get('primary_Language')!r}."
            )


def _configured_update_fields(settings: Settings | None) -> set[str] | None:
    raw_value = getattr(settings, "import_update_fields", "all") if settings is not None else "all"
    if not raw_value or str(raw_value).strip().lower() == "all":
        return None
    fields = {
        item.strip().lower()
        for item in str(raw_value).replace(";", ",").split(",")
        if item.strip()
    }
    return fields or None


def _should_update_section(update_fields: set[str] | None, *names: str) -> bool:
    if update_fields is None:
        return True
    return any(name.lower() in update_fields for name in names)


def _should_update_field(update_fields: set[str], column: str) -> bool:
    field = column.strip('"').lower()
    if field in update_fields:
        return True

    groups = {
        "names": {
            "name",
            "complete_name",
            "given_name",
            "family_name",
            "gf_name_eng",
            "first_name_amh",
            "family_name_amh",
            "gf_name_amh",
            "first_name_other",
            "family_name_other",
            "gf_name_other",
        },
        "phones": {"phone", "mobile", "has_personal_phone"},
        "phone_ids": {"phone", "mobile", "has_personal_phone"},
        "location": {"region", "zone", "woreda", "kebele", "partner_longitude", "partner_latitude"},
        "demographics": {"gender", "birthdate", "birthdate_ec", "age_int", "is_disabled", "martial_status", "education"},
        "household": {
            "hh_is_household_head",
            "size_of_family",
            "number_of_children_in_family",
            "number_of_males_in_family",
            "number_of_females_in_family",
        },
        "farming": {
            "is_farmer",
            "farming_type",
            "is_psnp_user",
            "primary_cooperatives",
            "cooperative_unions",
            "primary_commodity",
            "do_you_use_fertilizer",
            "do_you_use_pesticide",
            "do_you_use_insecticide",
            "do_you_use_improved_seed",
            "access_to_machinery",
            "has_finance_access",
        },
        "ids": {"has_national_id"},
        "metadata": {"enumerator_id", "additional_g2p_info", "rec_import_source", "source"},
    }
    return any(group in update_fields and field in columns for group, columns in groups.items())


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _is_finalized_farmer_odk_ack_id(value: Any) -> bool:
    text = _clean_text(value)
    return bool(text and _FINALIZED_FARMER_ODK_ACK_RE.match(text))


def _has_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return True


def _selection(value: Any) -> str | None:
    text = _clean_text(value)
    return text.lower().replace(" ", "_") if text else None


def _normalize_education(value: Any) -> str | None:
    text = _selection(value)
    if text in {"can_read_write", "read_and_write", "read_write"}:
        return "read_write"
    if text and text.startswith("intermediary"):
        return "intermediary"
    return text


def _normalize_land_ownership(value: Any) -> str:
    text = _selection(value) or "owner"
    if text in {"rental", "renting"}:
        return "tenant"
    if text in {"crop_share", "crop_sharing"}:
        return "crop_share"
    return text


def _land_certificate_provided(item: dict[str, Any]) -> bool | None:
    certificate = item.get("land_certificate_provided")
    if certificate is None:
        certificate = item.get("hh_member_land_certificate_provided")
    if certificate is None:
        certificate = item.get("land_certificate")
    if certificate is None:
        certificate = item.get("hh_member_land_certificate")
    if isinstance(certificate, dict):
        return True
    if isinstance(certificate, str) and certificate.strip():
        return True
    return _to_bool(certificate)


def _land_certificate_value(item: dict[str, Any]) -> str | None:
    certificate = item.get("land_certificate")
    if certificate is None:
        certificate = item.get("hh_member_land_certificate")
    if isinstance(certificate, dict):
        return certificate.get("data_base64") or certificate.get("url") or certificate.get("filename")
    return _clean_text(certificate)


def _land_certificate_payload(item: dict[str, Any]) -> dict[str, Any] | None:
    certificate = item.get("land_certificate")
    if certificate is None:
        certificate = item.get("hh_member_land_certificate")
    if not certificate:
        return None
    if isinstance(certificate, dict):
        content = certificate.get("content") or certificate.get("data_base64")
        if not content:
            return None
        return {
            "filename": certificate.get("filename") or "land_certificate",
            "content_type": certificate.get("content_type"),
            "content": content,
        }
    text = _clean_text(certificate)
    if not text or text.startswith("http://") or text.startswith("https://"):
        return None
    return {
        "filename": "land_certificate",
        "content": text,
    }


def _payload_land_ids(payload: dict[str, Any]) -> list[str]:
    land_ids = []
    for item in payload.get("land_information_ids") or []:
        if not isinstance(item, dict):
            continue
        land_id = _clean_text(item.get("land_id") or item.get("hh_member_land_id"))
        if land_id:
            land_ids.append(land_id)
    for farmer in payload.get("additional_farmers") or []:
        if isinstance(farmer, dict):
            land_ids.extend(_payload_land_ids(farmer))
    return sorted(set(land_ids))


def _land_integration_status(item: dict[str, Any]) -> str | None:
    narlais_match = item.get("land_narlais_match")
    if narlais_match is None:
        narlais_match = item.get("hh_member_land_narlais_match")
    matched = _to_bool(narlais_match)
    if matched is True:
        return "valid"
    if matched is False:
        return "invalid"
    return None


def _format_uid(value: Any) -> str | None:
    digits = _DIGITS_RE.sub("", str(value))
    if len(digits) != 12:
        return None
    return f"{digits[0:4]} {digits[4:8]} {digits[8:12]}"


def _clean_base64(value: Any) -> str | None:
    text = _clean_text(value)
    if not text:
        return None
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    return text


def _decode_base64(value: str | None) -> bytes:
    if not value:
        return b""
    return base64.b64decode(value, validate=True)


def _guess_content_type(filename: str) -> str:
    return mimetypes.guess_type(filename)[0] or "application/octet-stream"


def _file_extension(filename: str, content_type: str) -> str | None:
    if "." in filename:
        return filename.rsplit(".", 1)[-1].lower()
    extension = mimetypes.guess_extension(content_type)
    return extension.lstrip(".") if extension else None


def _human_file_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


_SLUG_INVALID_RE = re.compile(r"[^-a-z0-9_]+")


def _slugify(text: str) -> str:
    slug = _SLUG_INVALID_RE.sub("-", text.lower()).strip("-")
    return slug or "file"


def _guess_mimetype_from_bytes(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def _normalize_phone(value: Any) -> str | None:
    digits = _DIGITS_RE.sub("", str(value or ""))
    return digits or None


def _primary_phone(payload: dict[str, Any]) -> str | None:
    for phone in payload.get("phone_ids") or []:
        phone_no = _normalize_phone(phone.get("phone_no"))
        if phone_no:
            return f"+{phone_no}"
    return None


def _compose_name(payload: dict[str, Any]) -> str:
    parts = [payload.get("given_name"), payload.get("family_name"), payload.get("gf_name_eng")]
    return " ".join(str(part).strip() for part in parts if part)


def _to_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"yes", "true", "1"}:
        return True
    if text in {"no", "false", "0"}:
        return False
    return None


def _to_decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _parse_date(value: Any) -> date | None:
    text = _clean_text(value)
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None


def _ethiopian_to_gregorian(value: Any) -> date | None:
    text = _clean_text(value)
    if not text:
        return None
    match = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if not match:
        return None
    year, month, day = (int(part) for part in match.groups())
    if month < 1 or month > 13:
        return None
    max_day = 6 if month == 13 and year % 4 == 3 else 5 if month == 13 else 30
    if day < 1 or day > max_day:
        return None
    try:
        new_year = date(year + 7, 9, 12 if year % 4 == 0 else 11)
    except ValueError:
        return None
    return new_year + timedelta(days=(month - 1) * 30 + day - 1)


def _gregorian_to_ethiopian(value: Any) -> str | None:
    gregorian_date = value if isinstance(value, date) else _parse_date(value)
    if not gregorian_date:
        return None

    for year in range(gregorian_date.year - 8, gregorian_date.year - 5):
        start = _ethiopian_new_year(year)
        next_start = _ethiopian_new_year(year + 1)
        if start <= gregorian_date < next_start:
            offset = (gregorian_date - start).days
            month = offset // 30 + 1
            day = offset % 30 + 1
            return f"{year:04d}-{month:02d}-{day:02d}"
    return None


def _ethiopian_new_year(year: int) -> date:
    return date(year + 7, 9, 12 if year % 4 == 0 else 11)


def _birthdate_from_age(age: Any) -> date | None:
    age_int = _to_int(age)
    if age_int is None:
        return None
    return date(datetime.utcnow().year - age_int, 9, 1)


def _birthdate_values(payload: dict[str, Any]) -> tuple[date | None, str | None]:
    birthdate = _parse_date(payload.get("birthdate"))
    birthdate_ec = _clean_text(payload.get("birthdate_ec"))

    if birthdate is None and birthdate_ec:
        birthdate = _ethiopian_to_gregorian(birthdate_ec)
    if birthdate is None:
        birthdate = _birthdate_from_age(payload.get("age"))
    if not birthdate_ec and birthdate:
        birthdate_ec = _gregorian_to_ethiopian(birthdate)

    return birthdate, birthdate_ec


def _split_codes(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [_clean_text(item) for item in value if _clean_text(item)]
    return [_clean_text(item) for item in str(value).split() if _clean_text(item)]


def _additional_info(payload: dict[str, Any]) -> dict[str, Any] | None:
    info = {}
    other_income_type = _clean_text(payload.get("other_income_type"))
    if other_income_type:
        info["other_income_type"] = other_income_type
    return info or None


def _mavuno_farm_id(payload: dict[str, Any]) -> str | None:
    metadata = payload.get("mavuno_source_metadata") or {}
    if not isinstance(metadata, dict):
        return None
    return _clean_text(metadata.get("farm_id"))


def _payload_source(payload: dict[str, Any]) -> str | None:
    metadata = payload.get("mavuno_source_metadata") or {}
    if isinstance(metadata, dict):
        source = metadata.get("sync_source") or metadata.get("source")
        if source:
            return str(source).strip().lower()
    source = payload.get("source")
    return str(source).strip().lower() if source else None


def _should_use_farmer_odk_ack_id(payload: dict[str, Any]) -> bool:
    return _payload_source(payload) == "odk"


def _jsonb(value: Any) -> Any:
    if value is None:
        return None
    try:
        from psycopg.types.json import Jsonb

        return Jsonb(value)
    except ImportError:
        return json.dumps(value)
