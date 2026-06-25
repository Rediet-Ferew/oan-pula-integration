import unittest
from types import SimpleNamespace

from mavuno_import_api import main
from mavuno_import_api.odoo_direct_db import DirectImportResult, _validate_farmer_payload
from mavuno_import_api.schemas import MavunoBatchImportRequest


class _FakeActionDatabase:
    def __init__(self):
        self.schema_ensured = False

    def ensure_image_action_schema(self):
        self.schema_ensured = True


class _FakeDirectDatabase:
    def __init__(self):
        self.imported = []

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


def _settings():
    return SimpleNamespace(
        mavuno_import_xmlid="test.import",
        import_write_target="odoo_direct",
        async_import_enabled=False,
        intake_enabled=False,
        image_fetch_enabled=False,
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
        "uid": "1618 4959 3103",
        "phone_ids": [{"phone_no": "251941316475", "phone_type": "primary"}],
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
                            fan="FAN-002",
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


if __name__ == "__main__":
    unittest.main()
