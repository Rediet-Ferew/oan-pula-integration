import unittest

from mavuno_import_api.failed_profile_report import mavuno_farm_id


class MavunoFarmIdTests(unittest.TestCase):
    def test_extracts_structured_payload_id(self):
        self.assertEqual(
            mavuno_farm_id({}, {"source_metadata": {"farm_id": "ET-123"}}),
            "ET-123",
        )

    def test_extracts_legacy_payload_id(self):
        self.assertEqual(
            mavuno_farm_id({}, {"mavuno_source_metadata": {"farm_id": "ET-123"}}),
            "ET-123",
        )

    def test_extracts_wrapped_payload_id(self):
        self.assertEqual(
            mavuno_farm_id({"payload": {"source_metadata": {"farm_id": "ET-123"}}}, {}),
            "ET-123",
        )

    def test_extracts_top_level_land_information_id(self):
        self.assertEqual(
            mavuno_farm_id({"farm_id": "ET-456"}, {}),
            "ET-456",
        )

    def test_returns_none_when_no_id_is_present(self):
        self.assertIsNone(mavuno_farm_id({}, {}))
