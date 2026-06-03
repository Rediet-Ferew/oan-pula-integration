import unittest
import json
from pathlib import Path

from mavuno_import_api.payload_mapper import normalize_batch_record, normalize_payload
from mavuno_import_api.templates import build_record_payload_template


class PayloadMapperTests(unittest.TestCase):
    def test_record_template_uses_farmer_not_primary_farmer(self):
        payload = build_record_payload_template()

        self.assertIn("farmer", payload)
        self.assertNotIn("primary_farmer", payload)
        self.assertNotIn("other_household_members", payload)
        self.assertEqual(len(payload["additional_farmers"]), 2)

    def test_structured_payload_is_mapped_to_legacy_keys(self):
        normalized = normalize_batch_record(
            {
                "record_id": "mavuno-0001",
                "payload": build_record_payload_template(),
            }
        )

        payload = normalized["payload"]
        self.assertEqual(payload["hh_is_household_head"], "yes")
        self.assertEqual(payload["given_name"], "ABEBE")
        self.assertEqual(payload["odk_reference_id"], "ABC-1234-5678-9012-3456-789012")
        self.assertEqual(len(payload["additional_farmers"]), 2)
        self.assertEqual(payload["additional_farmers"][0]["household_relationship"], "Wife")
        self.assertEqual(payload["additional_farmers"][0]["land_information_ids"][0]["hh_member_land_id"], "LAND-0002")
        self.assertEqual(payload["land_information_ids"][0]["land_id"], "LAND-0001")

    def test_current_mavuno_sample_shape_is_mapped(self):
        sample_path = Path(__file__).resolve().parents[1] / "mavuno_ati_sample_3farmer.json"
        sample = json.loads(sample_path.read_text(encoding="utf-8"))
        record = sample["batch_request_template"]["records"][0]

        normalized = normalize_batch_record(record)
        payload = normalized["payload"]

        self.assertEqual(payload["given_name"], "LINDA")
        self.assertEqual(payload["region"], "South Ethiopia")
        self.assertEqual(payload["zone"], "Welaita")
        self.assertEqual(payload["woreda"], "Duguno Fango")
        self.assertEqual(payload["kebele"], "Sore")
        self.assertEqual(payload["land_information_ids"][0]["land_kebele"], "Sore")
        self.assertEqual(payload["first_name_other"], "Emily")
        self.assertEqual(payload["data_enumerator_organization"], "ATI")
        self.assertEqual(payload["data_enumerator_odk_id"], "47378190-96da-1dac-72ff-5d2a386ecbe0")
        self.assertEqual(payload["mavuno_source_metadata"]["farm_id"], "ET-a043bae1603803a8-1")
        self.assertEqual(payload["survey_images"][0]["label"], "farmer_photo")
        self.assertEqual(
            payload["land_information_ids"][0]["land_certificate"],
            "https://image_url.example",
        )
        self.assertIs(payload["land_information_ids"][0]["land_certificate_provided"], True)

    def test_fan_national_id_type_is_mapped(self):
        payload = normalize_payload(
            {
                "farmer": {
                    "names": {"english": {"given": "A", "family": "B"}},
                    "national_id": {"type": "fan", "value": "FAN-123"},
                }
            }
        )

        self.assertEqual(payload["fan"], "FAN-123")
        self.assertIsNone(payload["uid"])
        self.assertIsNone(payload["rid"])

    def test_structured_birthdate_maps_to_ethiopian_birthdate_field(self):
        payload = normalize_payload(
            {
                "farmer": {
                    "names": {"english": {"given": "HANA", "family": "MILLION"}},
                    "demographics": {"birthdate": "1987-10-11"},
                }
            }
        )

        self.assertEqual(payload["birthdate_ec"], "1987-10-11")
        self.assertNotIn("birthdate", payload)


if __name__ == "__main__":
    unittest.main()
