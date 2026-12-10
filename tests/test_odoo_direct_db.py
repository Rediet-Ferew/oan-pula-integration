import unittest
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from mavuno_import_api.odoo_direct_db import (
    IMPORT_SOURCE_CODE,
    _Writer,
    _additional_info,
    _clean_base64,
    _configured_update_fields,
    _format_uid,
    _ethiopian_to_gregorian,
    _gregorian_to_ethiopian,
    _guess_mimetype_from_bytes,
    _is_finalized_farmer_odk_ack_id,
    _land_certificate_payload,
    _land_certificate_value,
    _land_certificate_provided,
    _land_integration_status,
    _mavuno_farm_id,
    _normalize_education,
    _normalize_land_ownership,
    _normalize_phone,
    _should_use_farmer_odk_ack_id,
    _slugify,
    _split_codes,
    _validate_farmer_payload,
)


class _FakeCursor:
    def __init__(self, rowcount=0, missing_lookup_values=None):
        self.queries = []
        self.rowcount = rowcount
        self.missing_lookup_values = set(missing_lookup_values or [])

    def execute(self, query, params=None):
        self.query = query
        self.params = params
        self.queries.append((query, params))

    def fetchone(self):
        if "FROM res_company" in self.query:
            return (1,)
        if "FROM g2p_id_type" in self.query:
            return (self.params[0],)
        if "FROM res_partner WHERE id = %s" in self.query and "woreda" in self.query:
            return (1,)
        if "FROM gender_type" in self.query:
            if self.params and self.params[0] in self.missing_lookup_values:
                return None
            return (1,)
        if "lower(code) = lower(%s)" in self.query:
            if self.params and self.params[0] in self.missing_lookup_values:
                return None
            return (1,)
        return None


def _location_payload(**overrides):
    payload = {
        "region": "Oromia",
        "zone": "Jimma",
        "woreda": "Mana",
        "kebele": "Kela Guda",
        "gender": "female",
        "education": "read_write",
        "martial_status": "single",
        "is_psnp_user": "no",
        "hh_income_type": "crop",
        "size_of_family": 4,
        "number_of_males_in_family": 2,
        "number_of_females_in_family": 2,
        "number_of_children_in_family": 1,
    }
    payload.update(overrides)
    return payload


class OdooDirectDatabaseMappingTests(unittest.TestCase):
    def test_static_import_source_code_is_pula(self):
        self.assertEqual(IMPORT_SOURCE_CODE, "pula")

    def test_direct_database_connects_to_odoo_database_url(self):
        from mavuno_import_api.odoo_direct_db import OdooDirectDatabase

        settings = SimpleNamespace(
            odoo_database_configured=True,
            odoo_database_url="postgresql://odoo-db",
            database_url="postgresql://api-db",
        )
        database = OdooDirectDatabase(settings)
        psycopg = Mock()

        with patch.dict("sys.modules", {"psycopg": psycopg}):
            database._connect()

        psycopg.connect.assert_called_once_with("postgresql://odoo-db")

    def test_import_farmer_rejects_missing_mavuno_farmer_id_before_connecting(self):
        from mavuno_import_api.odoo_direct_db import OdooDirectDatabase

        database = OdooDirectDatabase.__new__(OdooDirectDatabase)
        database.settings = SimpleNamespace(odoo_database_configured=True)
        database._connect = Mock(side_effect=AssertionError("should not connect"))

        with self.assertRaisesRegex(ValueError, "Mavuno Farmer ID"):
            database.import_farmer(
                {
                    "data_enumerator_name": "Enumerator One",
                    "odk_submission_date": "2026-06-22T10:00:00Z",
                    "given_name": "LINDA",
                    "family_name": "JACKSON",
                    "gf_name_eng": "BROWN",
                    "uid": "1618 4959 3103",
                    "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
                }
            )

        database._connect.assert_not_called()

    def test_import_farmer_rejects_missing_national_id_before_connecting(self):
        from mavuno_import_api.odoo_direct_db import OdooDirectDatabase

        database = OdooDirectDatabase.__new__(OdooDirectDatabase)
        database.settings = SimpleNamespace(odoo_database_configured=True)
        database._connect = Mock(side_effect=AssertionError("should not connect"))

        with self.assertRaisesRegex(ValueError, "UID, RID, or FAN"):
            database.import_farmer(
                {
                    "mavuno_source_metadata": {"farm_id": "ET-test-farm"},
                    "data_enumerator_name": "Enumerator One",
                    "odk_submission_date": "2026-06-22T10:00:00Z",
                    "given_name": "LINDA",
                    "family_name": "JACKSON",
                    "gf_name_eng": "BROWN",
                    "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
                }
            )

        database._connect.assert_not_called()

    def test_import_farmer_rejects_missing_phone_number_before_connecting(self):
        from mavuno_import_api.odoo_direct_db import OdooDirectDatabase

        database = OdooDirectDatabase.__new__(OdooDirectDatabase)
        database.settings = SimpleNamespace(odoo_database_configured=True)
        database._connect = Mock(side_effect=AssertionError("should not connect"))

        with self.assertRaisesRegex(ValueError, "phone number"):
            database.import_farmer(
                {
                    "mavuno_source_metadata": {"farm_id": "ET-test-farm"},
                    "data_enumerator_name": "Enumerator One",
                    "odk_submission_date": "2026-06-22T10:00:00Z",
                    "given_name": "LINDA",
                    "family_name": "JACKSON",
                    "gf_name_eng": "BROWN",
                    "uid": "1618 4959 3103",
                    "phone_ids": ["251941316475"],
                }
            )

        database._connect.assert_not_called()

    def test_existing_land_certificate_land_ids_uses_matched_partner(self):
        class _Connection:
            def __init__(self):
                self.cursor_instance = _Cursor()

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def cursor(self):
                return self.cursor_instance

        class _Cursor:
            def __init__(self):
                self.query = ""
                self.params = None

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def execute(self, query, params=None):
                self.query = query
                self.params = params

            def fetchone(self):
                if "FROM g2p_reg_id reg" in self.query:
                    return (63,)
                return None

            def fetchall(self):
                if "FROM g2p_land_information" in self.query:
                    return [("LAND-1",)]
                return []

        from mavuno_import_api.odoo_direct_db import OdooDirectDatabase

        database = OdooDirectDatabase.__new__(OdooDirectDatabase)
        database.settings = None
        connection = _Connection()
        database._connect = lambda: connection

        existing = database.existing_land_certificate_land_ids(
            {
                "given_name": "LINK",
                "family_name": "PATH",
                "gf_name_eng": "HEAD",
                "uid": "1618 4959 3103",
                "data_enumerator_name": "Enumerator One",
                "odk_submission_date": "2026-06-22T10:00:00Z",
                "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
                "mavuno_source_metadata": {"farm_id": "ET-existing-farm"},
                "gender": "female",
                "hh_is_household_head": "yes",
                "farming_type": "crop_farming",
                "primary_Language": "wal",
                "first_name_other": "Emily",
                "family_name_other": "Garcia",
                "gf_name_other": "Davis",
                "education": "read_write",
                "martial_status": "single",
                "is_psnp_user": "no",
                "hh_income_type": "crop",
                "size_of_family": 4,
                "number_of_males_in_family": 2,
                "number_of_females_in_family": 2,
                "number_of_children_in_family": 1,
                "age": 30,
                "land_information_ids": [
                    {"land_id": "LAND-1"},
                    {"land_id": "LAND-2"},
                ],
            }
        )

        self.assertEqual(existing, {"LAND-1"})
        self.assertEqual(connection.cursor_instance.params, (63, ["LAND-1", "LAND-2"]))

    def test_partner_values_apply_partner_defaults(self):
        writer = _Writer(_FakeCursor())

        values = writer._partner_values(
            _location_payload(given_name="HANA", family_name="MILLION", birthdate_ec="1987-10-11")
        )

        self.assertEqual(values["state"], "draft")
        self.assertEqual(values["registration_date"], date.today())
        self.assertEqual(values["birthdate_ec"], "1987-10-11")
        self.assertEqual(values["birthdate"], date(1995, 6, 18))

    def test_partner_values_convert_gregorian_birthdate_to_ethiopian(self):
        writer = _Writer(_FakeCursor())

        values = writer._partner_values(
            _location_payload(given_name="HANA", family_name="MILLION", birthdate="1996-09-01")
        )

        self.assertEqual(values["birthdate"], date(1996, 9, 1))
        self.assertEqual(values["birthdate_ec"], "1988-12-26")

    def test_partner_values_calculate_both_birthdates_from_age(self):
        writer = _Writer(_FakeCursor())

        values = writer._partner_values(
            _location_payload(given_name="HANA", family_name="MILLION", age=46)
        )

        expected_birthdate = date(datetime.utcnow().year - 46, 9, 1)
        self.assertEqual(values["birthdate"], expected_birthdate)
        self.assertEqual(values["birthdate_ec"], _gregorian_to_ethiopian(expected_birthdate))

    def test_update_partner_writes_current_registration_date(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer.update_partner(10, _location_payload(given_name="HANA", family_name="MILLION"))

        self.assertIn("registration_date = %s", cursor.query)
        self.assertIn(date.today(), cursor.params)

    def test_partner_values_requires_location_values(self):
        writer = _Writer(_FakeCursor())

        with self.assertRaisesRegex(ValueError, "Missing required location value: region"):
            writer._partner_values(_location_payload(region=""))

    def test_partner_values_rejects_unmatched_location_values(self):
        writer = _Writer(_FakeCursor(missing_lookup_values={"Unknown Region"}))

        with self.assertRaisesRegex(ValueError, "Location match not found for region: Unknown Region"):
            writer._partner_values(_location_payload(region="Unknown Region"))

    def test_partner_values_rejects_zone_not_belonging_to_region(self):
        class _WrongParentCursor:
            def execute(self, query, params=None):
                self.query = query
                self.params = params

            def fetchone(self):
                if "AND region = %s" in self.query:
                    return None
                if "lower(code) = lower(%s)" in self.query:
                    return (1,)
                return None

        writer = _Writer(_WrongParentCursor())

        with self.assertRaisesRegex(ValueError, "does not belong to the resolved parent location"):
            writer._partner_values(_location_payload())

    def test_upsert_land_rejects_kebele_not_belonging_to_partner_woreda(self):
        class _WrongParentCursor:
            def execute(self, query, params=None):
                self.query = query
                self.params = params

            def fetchone(self):
                if "FROM res_partner WHERE id = %s" in self.query:
                    return (99,)
                if "AND woreda = %s" in self.query:
                    return None
                return (1,)

        writer = _Writer(_WrongParentCursor())

        with self.assertRaisesRegex(ValueError, "does not belong to the farmer's registered woreda"):
            writer.upsert_land(10, [{"land_id": "LAND-1", "land_kebele": "Wrong Kebele"}])

    def test_find_existing_partner_checks_mavuno_farmer_id_first(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer.find_existing_partner(
            {
                "odk_reference_id": "odk-1",
                "mavuno_source_metadata": {"farm_id": "ET-a043bae1603803a8-1"},
                "uid": "1618 4959 3103",
            }
        )

        self.assertEqual(cursor.queries[0][1], ("Mavuno Farmer ID", "ET-a043bae1603803a8-1"))

    def test_find_existing_partner_does_not_use_farmer_odk_ack_id_for_mavuno_source(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer.find_existing_partner(
            {
                "odk_reference_id": "ET-mavuno-reference",
                "uid": "1618 4959 3103",
                "mavuno_source_metadata": {"sync_source": "mavuno"},
            }
        )

        queried_types = [params[0] for _, params in cursor.queries]
        self.assertNotIn("Farmer ODK ACK ID", queried_types)
        self.assertIn("UID", queried_types)

    def test_find_existing_partner_does_not_use_farmer_odk_ack_id_for_odk_source(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer.find_existing_partner(
            {
                "odk_reference_id": "ODK-reference",
                "uid": "1618 4959 3103",
                "mavuno_source_metadata": {"sync_source": "odk"},
            }
        )

        queried_types = [params[0] for _, params in cursor.queries]
        self.assertNotIn("Farmer ODK ACK ID", queried_types)

    def test_partner_import_source_reads_lowercase_source_code(self):
        class _SourceCursor(_FakeCursor):
            def fetchone(self):
                if "g2p_import_source" in self.query:
                    return ("ODK", None)
                return super().fetchone()

        cursor = _SourceCursor()
        writer = _Writer(cursor)

        self.assertEqual(writer.partner_import_source(63), "odk")
        self.assertIn("partner.rec_import_source", cursor.query)

    def test_partner_import_source_falls_back_to_jsonb_name(self):
        class _SourceCursor(_FakeCursor):
            def fetchone(self):
                if "g2p_import_source" in self.query:
                    return (None, {"en_US": "ODK", "fr_FR": "ODK"})
                return super().fetchone()

        cursor = _SourceCursor()
        writer = _Writer(cursor)

        self.assertEqual(writer.partner_import_source(63), "odk")

    def test_partner_import_source_returns_none_when_missing(self):
        class _SourceCursor(_FakeCursor):
            def fetchone(self):
                if "g2p_import_source" in self.query:
                    return (None, None)
                return super().fetchone()

        cursor = _SourceCursor()
        writer = _Writer(cursor)

        self.assertIsNone(writer.partner_import_source(63))

    def test_upsert_ids_does_not_write_farmer_odk_ack_id_for_mavuno_source(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer.upsert_ids(
            10,
            {
                "odk_reference_id": "ET-mavuno-reference",
                "uid": "1618 4959 3103",
                "mavuno_source_metadata": {
                    "sync_source": "mavuno",
                    "farm_id": "ET-mavuno-farm",
                },
            },
        )

        inserted_types = [params[1] for _, params in cursor.queries if params and len(params) > 1]
        self.assertNotIn("Farmer ODK ACK ID", inserted_types)

    def test_enqueue_farmer_id_generation_creates_pending_task(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer.enqueue_farmer_id_generation(10)

        self.assertIn("FROM g2p_que_background_task", cursor.queries[0][0])
        self.assertEqual(
            cursor.queries[0][1],
            (
                "id_generation_request_worker",
                '%"registrant_id": 10%',
                '%"registrant_id":10%',
            ),
        )
        self.assertIn("INSERT INTO g2p_que_background_task", cursor.queries[1][0])
        self.assertEqual(cursor.queries[1][1][0], 0)
        self.assertEqual(cursor.queries[1][1][1], "id_generation_request_worker")
        self.assertEqual(cursor.queries[1][1][3], "PENDING")
        self.assertIsNotNone(cursor.queries[1][1][4])

    def test_enqueue_farmer_id_generation_skips_existing_task(self):
        class _QueueCursor(_FakeCursor):
            def fetchone(self):
                if "FROM g2p_que_background_task" in self.query:
                    return (22,)
                return super().fetchone()

        cursor = _QueueCursor()
        writer = _Writer(cursor)

        writer.enqueue_farmer_id_generation(10)

        self.assertEqual(len(cursor.queries), 1)
        self.assertIn("FROM g2p_que_background_task", cursor.queries[0][0])

    def test_upsert_ids_does_not_write_farmer_odk_ack_id_for_odk_source(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer.upsert_ids(
            10,
            {
                "odk_reference_id": "ODK-reference",
                "mavuno_source_metadata": {"sync_source": "odk"},
            },
        )

        inserted_types = [params[1] for _, params in cursor.queries if params and len(params) > 1]
        self.assertNotIn("Farmer ODK ACK ID", inserted_types)

    def test_direct_import_can_skip_existing_partner_updates(self):
        class _Connection:
            def __init__(self):
                self.cursor_instance = _Cursor()
                self.committed = False

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def cursor(self):
                return self.cursor_instance

            def commit(self):
                self.committed = True

            def rollback(self):
                pass

        class _Cursor:
            def __init__(self):
                self.query = ""
                self.params = None

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def execute(self, query, params=None):
                self.query = query
                self.params = params

            def fetchone(self):
                if "reg.value ~" in self.query:
                    return None
                if "FROM g2p_reg_id" in self.query:
                    return (63,)
                if "rec_import_source" in self.query:
                    return (None, None)
                if "FROM res_partner" in self.query:
                    return ("LINK PATH FARMER",)
                return None

        from mavuno_import_api.odoo_direct_db import OdooDirectDatabase

        database = OdooDirectDatabase.__new__(OdooDirectDatabase)
        database.settings = None
        connection = _Connection()
        database._connect = lambda: connection

        result = database.import_farmer(
            {
                "given_name": "LINK",
                "family_name": "PATH",
                "gf_name_eng": "HEAD",
                "uid": "1618 4959 3103",
                "odk_reference_id": "ET-existing",
                "data_enumerator_name": "Enumerator One",
                "odk_submission_date": "2026-06-22T10:00:00Z",
                "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
                "mavuno_source_metadata": {"sync_source": "odk", "farm_id": "ET-existing-farm"},
                "gender": "female",
                "hh_is_household_head": "yes",
                "farming_type": "crop_farming",
                "primary_Language": "wal",
                "first_name_other": "Emily",
                "family_name_other": "Garcia",
                "gf_name_other": "Davis",
                "education": "read_write",
                "martial_status": "single",
                "is_psnp_user": "no",
                "hh_income_type": "crop",
                "size_of_family": 4,
                "number_of_males_in_family": 2,
                "number_of_females_in_family": 2,
                "number_of_children_in_family": 1,
                "age": 30,
            },
            allow_updates=False,
        )

        self.assertTrue(connection.committed)
        self.assertTrue(result.skipped)
        self.assertFalse(result.created)
        self.assertEqual(result.partner_id, 63)
        self.assertEqual(result.partner_name, "LINK PATH FARMER")

    def test_direct_import_skips_existing_odk_source_partner(self):
        class _Connection:
            def __init__(self):
                self.cursor_instance = _Cursor()
                self.committed = False

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def cursor(self):
                return self.cursor_instance

            def commit(self):
                self.committed = True

            def rollback(self):
                pass

        class _Cursor:
            def __init__(self):
                self.query = ""
                self.params = None
                self.queries = []

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def execute(self, query, params=None):
                self.query = query
                self.params = params
                self.queries.append(query)

            def fetchone(self):
                if "reg.value ~" in self.query:
                    return None
                if "FROM g2p_reg_id" in self.query:
                    return (63,)
                if "rec_import_source" in self.query:
                    return ("odk", None)
                if "FROM res_partner" in self.query:
                    return ("ODK SOURCE FARMER",)
                return None

        from mavuno_import_api.odoo_direct_db import OdooDirectDatabase

        database = OdooDirectDatabase.__new__(OdooDirectDatabase)
        database.settings = None
        connection = _Connection()
        database._connect = lambda: connection

        result = database.import_farmer(
            {
                "given_name": "SHOULD",
                "family_name": "SKIP",
                "gf_name_eng": "SOURCE",
                "uid": "1618 4959 3103",
                "data_enumerator_name": "Enumerator One",
                "odk_submission_date": "2026-06-22T10:00:00Z",
                "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
                "mavuno_source_metadata": {"farm_id": "ET-odk-source-farm"},
                "gender": "female",
                "hh_is_household_head": "yes",
                "farming_type": "crop_farming",
                "primary_Language": "wal",
                "first_name_other": "Emily",
                "family_name_other": "Garcia",
                "gf_name_other": "Davis",
                "education": "read_write",
                "martial_status": "single",
                "is_psnp_user": "no",
                "hh_income_type": "crop",
                "size_of_family": 4,
                "number_of_males_in_family": 2,
                "number_of_females_in_family": 2,
                "number_of_children_in_family": 1,
                "age": 30,
            },
            allow_updates=True,
        )

        self.assertTrue(connection.committed)
        self.assertTrue(result.skipped)
        self.assertFalse(result.created)
        self.assertEqual(result.partner_id, 63)
        self.assertEqual(result.partner_name, "ODK SOURCE FARMER")
        self.assertIn("ODK import source", result.reason)
        self.assertFalse(any("UPDATE res_partner" in query for query in connection.cursor_instance.queries))
        self.assertFalse(any("g2p_que_background_task" in query for query in connection.cursor_instance.queries))

    def test_direct_import_skips_existing_partner_with_finalized_farmer_odk_ack_id(self):
        class _Connection:
            def __init__(self):
                self.cursor_instance = _Cursor()
                self.committed = False

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def cursor(self):
                return self.cursor_instance

            def commit(self):
                self.committed = True

            def rollback(self):
                pass

        class _Cursor:
            def __init__(self):
                self.query = ""
                self.params = None
                self.queries = []

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def execute(self, query, params=None):
                self.query = query
                self.params = params
                self.queries.append(query)

            def fetchone(self):
                if "reg.value ~" in self.query:
                    return ("DBW-9931-6384-2025-0710-173412",)
                if "FROM g2p_reg_id" in self.query:
                    return (63,)
                if "FROM res_partner" in self.query:
                    return ("FINALIZED ACK FARMER",)
                return None

        from mavuno_import_api.odoo_direct_db import OdooDirectDatabase

        database = OdooDirectDatabase.__new__(OdooDirectDatabase)
        database.settings = None
        connection = _Connection()
        database._connect = lambda: connection

        result = database.import_farmer(
            {
                "given_name": "SHOULD",
                "family_name": "NOTUPDATE",
                "gf_name_eng": "FINAL",
                "uid": "1618 4959 3103",
                "data_enumerator_name": "Enumerator One",
                "odk_submission_date": "2026-06-22T10:00:00Z",
                "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
                "mavuno_source_metadata": {"farm_id": "ET-finalized-farm"},
                "gender": "female",
                "hh_is_household_head": "yes",
                "farming_type": "crop_farming",
                "primary_Language": "wal",
                "first_name_other": "Emily",
                "family_name_other": "Garcia",
                "gf_name_other": "Davis",
                "education": "read_write",
                "martial_status": "single",
                "is_psnp_user": "no",
                "hh_income_type": "crop",
                "size_of_family": 4,
                "number_of_males_in_family": 2,
                "number_of_females_in_family": 2,
                "number_of_children_in_family": 1,
                "age": 30,
            },
            allow_updates=True,
        )

        self.assertTrue(connection.committed)
        self.assertTrue(result.skipped)
        self.assertEqual(result.partner_id, 63)
        self.assertEqual(result.partner_name, "FINALIZED ACK FARMER")
        self.assertFalse(any("UPDATE res_partner" in query for query in connection.cursor_instance.queries))

    def test_update_partner_skips_empty_incoming_values(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer.update_partner(
            10,
            _location_payload(given_name="", family_name="MILLION", gf_name_eng=None, phone_ids=[]),
        )

        self.assertNotIn("given_name = %s", cursor.query)
        self.assertNotIn("gf_name_eng = %s", cursor.query)
        self.assertIn("family_name = %s", cursor.query)
        self.assertIn("MILLION", cursor.params)

    def test_update_partner_respects_selected_update_fields(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer.update_partner(
            10,
            _location_payload(given_name="HANA", family_name="MILLION", gender="female"),
            update_fields={"given_name"},
        )

        self.assertIn("given_name = %s", cursor.query)
        self.assertNotIn("family_name = %s", cursor.query)
        self.assertNotIn("gender = %s", cursor.query)
        self.assertIn("HANA", cursor.params)

    def test_update_partner_supports_selected_update_field_groups(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer.update_partner(
            10,
            _location_payload(
                given_name="HANA",
                family_name="MILLION",
                phone_ids=[{"phone_no": "251900000001", "phone_type": "mobile"}],
            ),
            update_fields={"phones"},
        )

        self.assertNotIn("given_name = %s", cursor.query)
        self.assertNotIn("family_name = %s", cursor.query)
        self.assertIn("phone = %s", cursor.query)
        self.assertIn("mobile = %s", cursor.query)

    def test_update_partner_skips_partner_update_when_no_partner_fields_are_allowed(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer.update_partner(
            10,
            _location_payload(given_name="HANA", family_name="MILLION"),
            update_fields={"land"},
        )

        self.assertNotIn("UPDATE res_partner", getattr(cursor, "query", ""))

    def test_configured_update_fields_parses_all_and_lists(self):
        self.assertIsNone(_configured_update_fields(SimpleNamespace(import_update_fields="all")))
        self.assertEqual(
            _configured_update_fields(SimpleNamespace(import_update_fields="family_name; phones, land")),
            {"family_name", "phones", "land"},
        )

    def test_upsert_land_does_not_replace_existing_values_with_empty_values(self):
        cursor = _FakeCursor(rowcount=1)
        writer = _Writer(cursor)

        writer.upsert_land(
            10,
            [
                {
                    "land_id": "LAND-1",
                    "land_ownership": "",
                    "total_land_area": "",
                    "land_kebele": "",
                    "land_certificate": None,
                }
            ],
        )

        self.assertIn("SET write_date = write_date", cursor.query)
        self.assertEqual(cursor.params, (10, "LAND-1"))

    def test_upsert_land_updates_only_non_empty_values(self):
        cursor = _FakeCursor(rowcount=1)
        writer = _Writer(cursor)

        writer.upsert_land(10, [{"land_id": "LAND-1", "total_land_area": "2.5"}])

        self.assertIn("total_land_area = %s", cursor.query)
        self.assertNotIn("land_certificate = %s", cursor.query)
        self.assertEqual(str(cursor.params[0]), "2.5")

    def test_upsert_land_writes_zero_area_on_update(self):
        cursor = _FakeCursor(rowcount=1)
        writer = _Writer(cursor)

        writer.upsert_land(10, [{"land_id": "LAND-1", "total_land_area": 0}])

        self.assertIn("total_land_area = %s", cursor.query)
        self.assertEqual(str(cursor.params[0]), "0")

    def test_normalize_land_ownership_maps_crop_sharing_to_crop_share(self):
        self.assertEqual(_normalize_land_ownership("Crop Sharing"), "crop_share")
        self.assertEqual(_normalize_land_ownership("crop_share"), "crop_share")

    def test_ethiopian_birthdate_is_converted_to_gregorian(self):
        self.assertEqual(_ethiopian_to_gregorian("1987-10-11"), date(1995, 6, 18))
        self.assertEqual(_ethiopian_to_gregorian("2016-01-01"), date(2023, 9, 12))
        self.assertEqual(_ethiopian_to_gregorian("2017-01-01"), date(2024, 9, 11))
        self.assertIsNone(_ethiopian_to_gregorian("2016-13-06"))

    def test_gregorian_birthdate_is_converted_to_ethiopian(self):
        self.assertEqual(_gregorian_to_ethiopian("1996-09-01"), "1988-12-26")
        self.assertEqual(_gregorian_to_ethiopian(date(2023, 9, 12)), "2016-01-01")
        self.assertIsNone(_gregorian_to_ethiopian("not-a-date"))

    def test_format_uid_adds_required_spacing(self):
        self.assertEqual(_format_uid("161849593103"), "1618 4959 3103")
        self.assertEqual(_format_uid("1618 4959 3103"), "1618 4959 3103")
        self.assertIsNone(_format_uid("123"))

    def test_finalized_farmer_odk_ack_id_format(self):
        self.assertTrue(_is_finalized_farmer_odk_ack_id("DBW-9931-6384-2025-0710-173412"))
        self.assertFalse(_is_finalized_farmer_odk_ack_id("ET-existing"))
        self.assertFalse(_is_finalized_farmer_odk_ack_id("dbw-9931-6384-2025-0710-173412"))

    def test_farmer_odk_ack_id_is_only_used_for_odk_source(self):
        self.assertTrue(_should_use_farmer_odk_ack_id({"mavuno_source_metadata": {"sync_source": "odk"}}))
        self.assertFalse(_should_use_farmer_odk_ack_id({"mavuno_source_metadata": {"sync_source": "mavuno"}}))
        self.assertFalse(_should_use_farmer_odk_ack_id({}))

    def test_normalizes_common_selection_aliases(self):
        self.assertEqual(_normalize_education("can_read_write"), "read_write")
        self.assertEqual(_normalize_education("read_and_write"), "read_write")
        self.assertEqual(_normalize_education("read_write"), "read_write")
        self.assertEqual(_normalize_education("intermediary (9-12)"), "intermediary")
        self.assertEqual(_normalize_land_ownership("renting"), "tenant")

    def test_maps_land_certificate_and_narlais_match(self):
        self.assertIs(_land_certificate_provided({"land_certificate": True}), True)
        self.assertIs(_land_certificate_provided({"land_certificate": "https://image_url.example"}), True)
        self.assertIs(_land_certificate_provided({"land_certificate_provided": True}), True)
        self.assertIs(_land_certificate_provided({"hh_member_land_certificate": {"filename": "cert.pdf"}}), True)
        self.assertIs(_land_certificate_provided({"land_certificate": False}), False)
        self.assertEqual(
            _land_certificate_value({"land_certificate": "https://image_url.example"}),
            "https://image_url.example",
        )
        self.assertEqual(
            _land_certificate_value(
                {
                    "land_certificate": {
                        "url": "https://image_url.example",
                        "data_base64": "aGVsbG8=",
                    }
                }
            ),
            "aGVsbG8=",
        )
        self.assertEqual(_land_integration_status({"land_narlais_match": True}), "valid")
        self.assertEqual(_land_integration_status({"hh_member_land_narlais_match": False}), "invalid")

    def test_land_certificate_payload_uses_plain_base64_content(self):
        payload = _land_certificate_payload(
            {
                "land_certificate": {
                    "filename": "land_certificate.jpg",
                    "content": "data:image/jpeg;base64,aGVsbG8=",
                    "content_type": "image/jpeg",
                }
            }
        )

        self.assertEqual(payload["filename"], "land_certificate.jpg")
        self.assertEqual(payload["content_type"], "image/jpeg")
        self.assertEqual(_clean_base64(payload["content"]), "aGVsbG8=")

    def test_land_certificate_payload_ignores_unfetched_url(self):
        self.assertIsNone(_land_certificate_payload({"land_certificate": "https://image_url.example"}))

    def test_storage_file_attachment_writes_raw_db_datas(self):
        cursor = _FakeCursor()
        writer = _Writer(cursor)

        writer._attach_storage_file_data(
            42,
            filename="land_certificate.png",
            content_type="image/png",
            decoded=b"hello",
            checksum="dummy-checksum",
        )

        self.assertIn("INSERT INTO ir_attachment", cursor.query)
        self.assertEqual(cursor.params[2], b"hello")
        self.assertEqual(cursor.params[3], 5)

    def test_normalizes_phone_digits(self):
        self.assertEqual(_normalize_phone("+251 941 316 475"), "251941316475")

    def test_split_codes_supports_strings_and_lists(self):
        self.assertEqual(_split_codes("crop livestock"), ["crop", "livestock"])
        self.assertEqual(_split_codes(["crop", "", None, "livestock"]), ["crop", "livestock"])

    def test_additional_info_preserves_other_income_type(self):
        self.assertEqual(
            _additional_info({"other_income_type": "daily labor"}),
            {"other_income_type": "daily labor"},
        )
        self.assertIsNone(_additional_info({"other_income_type": ""}))

    def test_mavuno_farm_id_comes_from_source_metadata(self):
        self.assertEqual(
            _mavuno_farm_id({"mavuno_source_metadata": {"farm_id": "ET-a043bae1603803a8-1"}}),
            "ET-a043bae1603803a8-1",
        )
        self.assertIsNone(_mavuno_farm_id({"mavuno_source_metadata": {}}))

    def test_validate_farmer_payload_formats_uid_in_place(self):
        payload = {
            "mavuno_source_metadata": {"farm_id": "ET-test-farm"},
            "data_enumerator_name": "Enumerator One",
            "odk_submission_date": "2026-06-22T10:00:00Z",
            "given_name": "LINDA",
            "family_name": "JACKSON",
                    "gf_name_eng": "BROWN",
            "uid": "161849593103",
            "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
            "gender": "female",
            "hh_is_household_head": "yes",
            "farming_type": "crop_farming",
            "primary_Language": "wal",
            "first_name_other": "Emily",
            "family_name_other": "Garcia",
            "gf_name_other": "Davis",
            "education": "read_write",
            "martial_status": "single",
            "is_psnp_user": "no",
            "hh_income_type": "crop",
            "size_of_family": 4,
            "number_of_males_in_family": 2,
            "number_of_females_in_family": 2,
            "number_of_children_in_family": 1,
            "age": 30,
        }

        _validate_farmer_payload(payload)

        self.assertEqual(payload["uid"], "1618 4959 3103")

    def test_validate_farmer_payload_requires_uid_rid_or_fan(self):
        with self.assertRaisesRegex(ValueError, "UID, RID, or FAN"):
            _validate_farmer_payload(
                {
                    "mavuno_source_metadata": {"farm_id": "ET-test-farm"},
                    "data_enumerator_name": "Enumerator One",
                    "odk_submission_date": "2026-06-22T10:00:00Z",
                    "given_name": "LINDA",
                    "family_name": "JACKSON",
                    "gf_name_eng": "BROWN",
                    "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
                }
            )

    def test_validate_farmer_payload_requires_grandfather_name(self):
        with self.assertRaisesRegex(ValueError, "gf_name_eng"):
            _validate_farmer_payload(
                {
                    "mavuno_source_metadata": {"farm_id": "ET-test-farm"},
                    "data_enumerator_name": "Enumerator One",
                    "odk_submission_date": "2026-06-22T10:00:00Z",
                    "given_name": "LINDA",
                    "family_name": "JACKSON",
                    "uid": "1618 4959 3103",
                    "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
                }
            )

    def test_validate_farmer_payload_requires_phone_number(self):
        with self.assertRaisesRegex(ValueError, "phone number"):
            _validate_farmer_payload(
                {
                    "mavuno_source_metadata": {"farm_id": "ET-test-farm"},
                    "data_enumerator_name": "Enumerator One",
                    "odk_submission_date": "2026-06-22T10:00:00Z",
                    "given_name": "LINDA",
                    "family_name": "JACKSON",
                    "gf_name_eng": "BROWN",
                    "uid": "1618 4959 3103",
                }
            )

    def test_validate_farmer_payload_requires_phone_type(self):
        with self.assertRaisesRegex(ValueError, "phone_type"):
            _validate_farmer_payload(
                {
                    "mavuno_source_metadata": {"farm_id": "ET-test-farm"},
                    "data_enumerator_name": "Enumerator One",
                    "odk_submission_date": "2026-06-22T10:00:00Z",
                    "given_name": "LINDA",
                    "family_name": "JACKSON",
                    "gf_name_eng": "BROWN",
                    "uid": "1618 4959 3103",
                    "phone_ids": [{"phone_no": "251941316475"}],
                }
            )

    def test_validate_farmer_payload_requires_mavuno_farmer_id(self):
        with self.assertRaisesRegex(ValueError, "Mavuno Farmer ID"):
            _validate_farmer_payload(
                {
                    "data_enumerator_name": "Enumerator One",
                    "odk_submission_date": "2026-06-22T10:00:00Z",
                    "given_name": "LINDA",
                    "family_name": "JACKSON",
                    "gf_name_eng": "BROWN",
                    "uid": "1618 4959 3103",
                    "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
                }
            )

    def test_validate_farmer_payload_requires_enumerator_name(self):
        with self.assertRaisesRegex(ValueError, "data_enumerator_name"):
            _validate_farmer_payload(
                {
                    "mavuno_source_metadata": {"farm_id": "ET-test-farm"},
                    "odk_submission_date": "2026-06-22T10:00:00Z",
                    "given_name": "LINDA",
                    "family_name": "JACKSON",
                    "gf_name_eng": "BROWN",
                    "uid": "1618 4959 3103",
                    "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
                }
            )

    def test_validate_farmer_payload_requires_valid_data_collection_date(self):
        with self.assertRaisesRegex(ValueError, "Data collection date"):
            _validate_farmer_payload(
                {
                    "mavuno_source_metadata": {"farm_id": "ET-test-farm"},
                    "data_enumerator_name": "Enumerator One",
                    "odk_submission_date": "not-a-date",
                    "given_name": "LINDA",
                    "family_name": "JACKSON",
                    "gf_name_eng": "BROWN",
                    "uid": "1618 4959 3103",
                    "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
                }
            )


def _base_farmer_payload(**overrides):
    payload = {
        "mavuno_source_metadata": {"farm_id": "ET-test-farm"},
        "data_enumerator_name": "Enumerator One",
        "odk_submission_date": "2026-06-22T10:00:00Z",
        "given_name": "LINDA",
        "family_name": "JACKSON",
        "gf_name_eng": "BROWN",
        "uid": "1618 4959 3103",
        "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
        "gender": "female",
        "hh_is_household_head": "yes",
        "farming_type": "crop_farming",
        "age": 30,
        "primary_Language": "wal",
        "first_name_other": "Emily",
        "family_name_other": "Garcia",
        "gf_name_other": "Davis",
        "education": "read_write",
        "martial_status": "single",
        "is_psnp_user": "no",
        "hh_income_type": "crop",
        "size_of_family": 4,
        "number_of_males_in_family": 2,
        "number_of_females_in_family": 2,
        "number_of_children_in_family": 1,
    }
    payload.update(overrides)
    return payload


class NewFarmerValidationRulesTests(unittest.TestCase):
    def test_accepts_a_fully_valid_payload(self):
        _validate_farmer_payload(_base_farmer_payload())

    def test_rejects_single_character_name(self):
        with self.assertRaisesRegex(ValueError, "given_name"):
            _validate_farmer_payload(_base_farmer_payload(given_name="L"))

    def test_rejects_name_with_digits(self):
        with self.assertRaisesRegex(ValueError, "family_name"):
            _validate_farmer_payload(_base_farmer_payload(family_name="JACKSON2"))

    def test_accepts_name_with_apostrophe_and_hyphen(self):
        _validate_farmer_payload(_base_farmer_payload(given_name="O'Brien-Smith"))

    def test_rejects_fan_that_is_not_16_digits(self):
        with self.assertRaisesRegex(ValueError, "FAN must be exactly 16 digits"):
            _validate_farmer_payload(_base_farmer_payload(uid=None, fan="12345"))

    def test_accepts_valid_16_digit_fan(self):
        _validate_farmer_payload(_base_farmer_payload(uid=None, fan="1234567890123456"))

    def test_rejects_phone_missing_country_code_digit_restriction(self):
        with self.assertRaisesRegex(ValueError, "primary or other phone number"):
            _validate_farmer_payload(
                _base_farmer_payload(phone_ids=[{"phone_no": "251012345678", "phone_type": "primary"}])
            )

    def test_rejects_secondary_only_phone(self):
        with self.assertRaisesRegex(ValueError, "primary or other phone number"):
            _validate_farmer_payload(
                _base_farmer_payload(phone_ids=[{"phone_no": "251941316475", "phone_type": "secondary"}])
            )

    def test_accepts_phone_without_leading_plus(self):
        _validate_farmer_payload(
            _base_farmer_payload(phone_ids=[{"phone_no": "251941316475", "phone_type": "other"}])
        )

    def test_accepts_phone_with_leading_plus(self):
        _validate_farmer_payload(
            _base_farmer_payload(phone_ids=[{"phone_no": "+251941316475", "phone_type": "primary"}])
        )

    def test_rejects_missing_gender(self):
        with self.assertRaisesRegex(ValueError, "gender"):
            _validate_farmer_payload(_base_farmer_payload(gender=None))

    def test_rejects_missing_household_head(self):
        with self.assertRaisesRegex(ValueError, "hh_is_household_head"):
            _validate_farmer_payload(_base_farmer_payload(hh_is_household_head=None))

    def test_rejects_invalid_household_head_value(self):
        with self.assertRaisesRegex(ValueError, "hh_is_household_head"):
            _validate_farmer_payload(_base_farmer_payload(hh_is_household_head="maybe"))

    def test_rejects_missing_farming_type(self):
        with self.assertRaisesRegex(ValueError, "farming_type"):
            _validate_farmer_payload(_base_farmer_payload(farming_type=None))

    def test_rejects_invalid_farming_type(self):
        with self.assertRaisesRegex(ValueError, "farming_type"):
            _validate_farmer_payload(_base_farmer_payload(farming_type="fishing"))

    def test_accepts_valid_education_value(self):
        _validate_farmer_payload(_base_farmer_payload(education="Can Read Write"))

    def test_rejects_invalid_education_value(self):
        with self.assertRaisesRegex(ValueError, "education"):
            _validate_farmer_payload(_base_farmer_payload(education="phd"))

    def test_rejects_invalid_marital_status(self):
        with self.assertRaisesRegex(ValueError, "martial_status"):
            _validate_farmer_payload(_base_farmer_payload(martial_status="engaged"))

    def test_rejects_invalid_psnp_value(self):
        with self.assertRaisesRegex(ValueError, "is_psnp_user"):
            _validate_farmer_payload(_base_farmer_payload(is_psnp_user="unsure"))

    def test_accepts_psnp_boolean(self):
        _validate_farmer_payload(_base_farmer_payload(is_psnp_user=True))

    def test_rejects_age_below_minimum(self):
        with self.assertRaisesRegex(ValueError, "age must be between 15 and 100"):
            _validate_farmer_payload(_base_farmer_payload(age=14))

    def test_rejects_age_above_maximum(self):
        with self.assertRaisesRegex(ValueError, "age must be between 15 and 100"):
            _validate_farmer_payload(_base_farmer_payload(age=101))

    def test_accepts_age_boundary_values(self):
        _validate_farmer_payload(_base_farmer_payload(age=15))
        _validate_farmer_payload(_base_farmer_payload(age=100))

    def test_accepts_birthdate_without_age(self):
        payload = _base_farmer_payload(birthdate="1995-06-18")
        payload.pop("age")
        _validate_farmer_payload(payload)

    def test_rejects_missing_birthdate_and_age(self):
        payload = _base_farmer_payload()
        payload.pop("age")
        with self.assertRaisesRegex(ValueError, "birthdate, birthdate_ec, or age"):
            _validate_farmer_payload(payload)

    def test_rental_ownership_normalizes_to_tenant(self):
        self.assertEqual(_normalize_land_ownership("rental"), "tenant")

    def test_rejects_missing_primary_language(self):
        payload = _base_farmer_payload(primary_Language=None)
        with self.assertRaisesRegex(ValueError, "primary_Language"):
            _validate_farmer_payload(payload)

    def test_amharic_primary_language_requires_amharic_names(self):
        payload = _base_farmer_payload(primary_Language="am")
        with self.assertRaisesRegex(ValueError, "first_name_amh"):
            _validate_farmer_payload(payload)

    def test_amharic_primary_language_accepted_with_amharic_names(self):
        payload = _base_farmer_payload(
            primary_Language="am",
            first_name_amh="አበበ",
            family_name_amh="ካሳ",
            gf_name_amh="ተስፋዬ",
        )
        _validate_farmer_payload(payload)

    def test_non_amharic_primary_language_requires_other_names(self):
        payload = _base_farmer_payload(primary_Language="om")
        payload.pop("first_name_other")
        with self.assertRaisesRegex(ValueError, "first_name_other"):
            _validate_farmer_payload(payload)

    def test_non_amharic_primary_language_accepted_with_other_names(self):
        _validate_farmer_payload(_base_farmer_payload(primary_Language="wal"))

    def test_rejects_missing_education(self):
        with self.assertRaisesRegex(ValueError, "education"):
            _validate_farmer_payload(_base_farmer_payload(education=None))

    def test_rejects_missing_marital_status(self):
        with self.assertRaisesRegex(ValueError, "martial_status"):
            _validate_farmer_payload(_base_farmer_payload(martial_status=None))

    def test_rejects_missing_psnp_value(self):
        with self.assertRaisesRegex(ValueError, "is_psnp_user"):
            _validate_farmer_payload(_base_farmer_payload(is_psnp_user=None))

    def test_rejects_missing_hh_income_type(self):
        with self.assertRaisesRegex(ValueError, "hh_income_type"):
            _validate_farmer_payload(_base_farmer_payload(hh_income_type=None))

    def test_rejects_missing_family_size_fields(self):
        for field_name in (
            "size_of_family",
            "number_of_males_in_family",
            "number_of_females_in_family",
            "number_of_children_in_family",
        ):
            with self.assertRaisesRegex(ValueError, field_name):
                _validate_farmer_payload(_base_farmer_payload(**{field_name: None}))

    def test_rejects_negative_family_size_field(self):
        with self.assertRaisesRegex(ValueError, "must not be negative"):
            _validate_farmer_payload(_base_farmer_payload(number_of_children_in_family=-1))

    def test_accepts_zero_family_size_fields(self):
        _validate_farmer_payload(
            _base_farmer_payload(
                size_of_family=0,
                number_of_males_in_family=0,
                number_of_females_in_family=0,
                number_of_children_in_family=0,
            )
        )

    def test_partner_values_rejects_gender_not_in_gender_type_table(self):
        writer = _Writer(_FakeCursor(missing_lookup_values={"nonbinary"}))

        with self.assertRaisesRegex(ValueError, "gender is required and must be a valid gender_type value"):
            writer._partner_values(_location_payload(gender="nonbinary"))

    def test_partner_values_accepts_gender_found_in_gender_type_table(self):
        writer = _Writer(_FakeCursor())

        values = writer._partner_values(_location_payload(gender="female"))

        self.assertEqual(values["gender"], "female")

    def test_replace_many2many_requires_hh_income_type(self):
        writer = _Writer(_FakeCursor())

        with self.assertRaisesRegex(ValueError, "hh_income_type"):
            writer.replace_many2many(10, {})

    def test_replace_many2many_rejects_unmatched_hh_income_type(self):
        writer = _Writer(_FakeCursor(missing_lookup_values={"not-a-real-code"}))

        with self.assertRaisesRegex(ValueError, "Could not resolve g2p_hh_income"):
            writer.replace_many2many(10, {"hh_income_type": "not-a-real-code"})


class SlugifyTests(unittest.TestCase):
    def test_replaces_invalid_characters_with_a_single_dash(self):
        self.assertEqual(_slugify("land certificate!!.jpg"), "land-certificate-jpg")

    def test_strips_leading_and_trailing_dashes(self):
        self.assertEqual(_slugify("---land_id-42---"), "land_id-42")

    def test_falls_back_to_file_when_nothing_survives(self):
        self.assertEqual(_slugify("!!!"), "file")


class GuessMimetypeFromBytesTests(unittest.TestCase):
    def test_detects_jpeg(self):
        self.assertEqual(_guess_mimetype_from_bytes(b"\xff\xd8\xff\xe0rest"), "image/jpeg")

    def test_detects_png(self):
        self.assertEqual(_guess_mimetype_from_bytes(b"\x89PNG\r\n\x1a\nrest"), "image/png")

    def test_detects_webp(self):
        self.assertEqual(_guess_mimetype_from_bytes(b"RIFF????WEBPrest"), "image/webp")

    def test_returns_none_for_unrecognized_bytes(self):
        self.assertIsNone(_guess_mimetype_from_bytes(b"not a real image"))


if __name__ == "__main__":
    unittest.main()
