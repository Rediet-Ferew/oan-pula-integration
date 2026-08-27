import unittest
from types import SimpleNamespace

from mavuno_import_api import main
from mavuno_import_api.odoo_direct_db import DirectImportResult, LandInformationUpdateResult, _validate_farmer_payload
from mavuno_import_api.schemas import MavunoBatchImportRequest, MavunoLandInformationBatchUpdateRequest


class _FakeActionDatabase:
    def __init__(self):
        self.schema_ensured = False
        self.image_actions = []

    def ensure_image_action_schema(self):
        self.schema_ensured = True

    def insert_image_action(self, **kwargs):
        self.image_actions.append(kwargs)
        return SimpleNamespace(id=len(self.image_actions), **kwargs)


class _FakeDirectDatabase:
    def __init__(self):
        self.imported = []
        self.land_updates = []

    def existing_land_certificate_land_ids(self, payload):
        _validate_farmer_payload(payload)
        return set()

    def import_farmer(self, payload, *, allow_updates=True):
        _validate_farmer_payload(payload)
        self.imported.append(payload)
        return DirectImportResult(
            partner_id=1000 + len(self.imported),
            partner_name=payload["name"],
            created=True,
        )

    def update_land_information(self, *, farm_id, national_id_fields, land_information_ids):
        self.land_updates.append(
            {
                "farm_id": farm_id,
                "national_id_fields": national_id_fields,
                "land_information_ids": land_information_ids,
            }
        )
        return LandInformationUpdateResult(
            partner_id=33,
            partner_name="LAND FARMER",
            status="success",
            land_records_processed=len(land_information_ids),
        )


def _settings():
    return SimpleNamespace(
        mavuno_import_xmlid="test.import",
        import_write_target="odoo_direct",
        async_import_enabled=False,
        intake_enabled=False,
        image_fetch_enabled=False,
        image_fetch_timeout_seconds=20,
        image_fetch_max_bytes=10485760,
        import_allow_updates=True,
        database_table="mavuno_import_records",
        land_certificate_vm_storage_enabled=False,
        image_retry_cache_enabled=False,
    )


def _valid_payload(**overrides):
    payload = {
        "mavuno_source_metadata": {"farm_id": "ET-test-farm-001"},
        "data_enumerator_name": "Enumerator One",
        "odk_submission_date": "2026-06-22T10:00:00Z",
        "name": "LINDA JACKSON",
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


def _request(records, *, stop_on_error=False):
    return MavunoBatchImportRequest.model_validate(
        {
            "batch_reference": "validation-test",
            "chunk_size": 3,
            "stop_on_error": stop_on_error,
            "records": records,
        }
    )


class ImportBatchValidationTests(unittest.TestCase):
    def setUp(self):
        self.original_settings = main.settings
        self.original_database = main._database
        self.original_direct_database = main._direct_database
        self.action_database = _FakeActionDatabase()
        self.direct_database = _FakeDirectDatabase()
        main.settings = _settings()
        main._database = lambda: self.action_database
        main._direct_database = lambda: self.direct_database

    def tearDown(self):
        main.settings = self.original_settings
        main._database = self.original_database
        main._direct_database = self.original_direct_database

    def test_valid_direct_batch_succeeds(self):
        response = main.import_batch(
            _request(
                [
                    {"record_id": "valid-1", "payload": _valid_payload()},
                    {
                        "record_id": "valid-2",
                        "payload": _valid_payload(
                            mavuno_source_metadata={"farm_id": "ET-test-farm-002"},
                            uid=None,
                            fan="1234567890123456",
                        ),
                    },
                ]
            )
        )

        self.assertEqual(response.succeeded, 2)
        self.assertEqual(response.failed, 0)
        self.assertEqual([item.status for item in response.chunks[0].results], ["success", "success"])

    def test_missing_mavuno_farmer_id_fails_without_importing(self):
        bad_payload = _valid_payload(mavuno_source_metadata={})

        response = main.import_batch(_request([{"record_id": "missing-farmer-id", "payload": bad_payload}]))

        self.assertEqual(response.succeeded, 0)
        self.assertEqual(response.failed, 1)
        self.assertIn("Mavuno Farmer ID", response.chunks[0].results[0].error)
        self.assertEqual(self.direct_database.imported, [])

    def test_missing_uid_rid_or_fan_fails_without_importing(self):
        bad_payload = _valid_payload(uid=None, rid=None, fan=None)

        response = main.import_batch(_request([{"record_id": "missing-national-id", "payload": bad_payload}]))

        self.assertEqual(response.succeeded, 0)
        self.assertEqual(response.failed, 1)
        self.assertIn("UID, RID, or FAN", response.chunks[0].results[0].error)
        self.assertEqual(self.direct_database.imported, [])

    def test_missing_phone_fails_without_importing(self):
        bad_payload = _valid_payload(phone_ids=[])

        response = main.import_batch(_request([{"record_id": "missing-phone", "payload": bad_payload}]))

        self.assertEqual(response.succeeded, 0)
        self.assertEqual(response.failed, 1)
        self.assertIn("phone number", response.chunks[0].results[0].error)
        self.assertEqual(self.direct_database.imported, [])

    def test_mixed_batch_continues_after_edge_case_when_stop_on_error_is_false(self):
        response = main.import_batch(
            _request(
                [
                    {"record_id": "valid-1", "payload": _valid_payload()},
                    {"record_id": "missing-phone", "payload": _valid_payload(phone_ids=[])},
                    {
                        "record_id": "valid-2",
                        "payload": _valid_payload(
                            mavuno_source_metadata={"farm_id": "ET-test-farm-003"},
                            uid=None,
                            rid="1" * 29,
                        ),
                    },
                ],
                stop_on_error=False,
            )
        )

        self.assertEqual(response.succeeded, 2)
        self.assertEqual(response.failed, 1)
        self.assertEqual(
            [item.status for item in response.chunks[0].results],
            ["success", "failed", "success"],
        )

    def test_land_information_endpoint_reuses_batch_land_mapping(self):
        request = MavunoLandInformationBatchUpdateRequest.model_validate(
            {
                "batch_reference": "land-batch-1",
                "chunk_size": 1,
                "records": [
                    {
                        "record_id": "land-update-1",
                        "farm_id": "ET-land-farm-1",
                        "national_id": {
                            "type": "fayda_qr",
                            "value": "32871012269166978480184514627",
                        },
                        "land_information": [
                            {
                                "land_id": "70612013/00628",
                                "ownership_type": "owner",
                                "total_land_area": 1.25,
                                "kebele": "Kela Guda",
                                "certificate": True,
                                "narlais_match": True,
                                "land_certificate_image": "https://example.test/certificate.webp",
                            }
                        ],
                    }
                ],
            }
        )

        response = main.update_land_information(request)

        self.assertEqual(response.succeeded, 1)
        self.assertEqual(response.failed, 0)
        self.assertEqual(response.chunks[0].results[0].status, "success")
        self.assertEqual(response.chunks[0].results[0].partner_id, 33)
        update = self.direct_database.land_updates[0]
        self.assertEqual(update["farm_id"], "ET-land-farm-1")
        self.assertEqual(update["national_id_fields"]["rid"], "32871012269166978480184514627")
        self.assertEqual(
            update["land_information_ids"],
            [
                {
                    "land_ownership": "owner",
                    "total_land_area": 1.25,
                    "land_id": "70612013/00628",
                    "land_kebele": "Kela Guda",
                    "other_land_kebele": None,
                    "land_certificate": "https://example.test/certificate.webp",
                    "land_certificate_provided": True,
                    "land_narlais_match": True,
                }
            ],
        )
        self.assertTrue(self.action_database.schema_ensured)


if __name__ == "__main__":
    unittest.main()
