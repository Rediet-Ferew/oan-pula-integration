import unittest
import json
from pathlib import Path

from mavuno_import_api.payload_mapper import (
    _normalize_ownership_for_validation,
    _validate_raw_land_item,
    map_land_information,
    normalize_batch_record,
    normalize_payload,
)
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

    def test_structured_birthdate_maps_to_gregorian_birthdate_field(self):
        payload = normalize_payload(
            {
                "farmer": {
                    "names": {"english": {"given": "HANA", "family": "MILLION"}},
                    "demographics": {"birthdate": "1996-09-01"},
                }
            }
        )

        self.assertEqual(payload["birthdate"], "1996-09-01")
        self.assertNotIn("birthdate_ec", payload)


class LandItemValidationTests(unittest.TestCase):
    def _owner_item(self, **overrides):
        item = {
            "ownership_type": "owner",
            "total_land_area": 1.5,
            "land_id": "LAND-1",
            "kebele": "Sore",
            "land_certificate_image": "https://example.test/cert.webp",
        }
        item.update(overrides)
        return item

    def test_accepts_a_fully_valid_owner_item(self):
        _validate_raw_land_item(self._owner_item())

    def test_rejects_invalid_ownership_type(self):
        with self.assertRaisesRegex(ValueError, "ownership_type"):
            _validate_raw_land_item(self._owner_item(ownership_type="squatting"))

    def test_rental_is_accepted_as_a_valid_ownership_type(self):
        _validate_raw_land_item(self._owner_item(ownership_type="rental"))

    def test_owner_requires_land_id(self):
        with self.assertRaisesRegex(ValueError, "land_id"):
            _validate_raw_land_item(self._owner_item(land_id=None))

    def test_owner_requires_positive_area(self):
        with self.assertRaisesRegex(ValueError, "total_land_area greater than 0"):
            _validate_raw_land_item(self._owner_item(total_land_area=None))

    def test_owner_rejects_zero_area(self):
        with self.assertRaisesRegex(ValueError, "total_land_area greater than 0"):
            _validate_raw_land_item(self._owner_item(total_land_area=0))

    def test_owner_requires_kebele(self):
        with self.assertRaisesRegex(ValueError, "kebele"):
            _validate_raw_land_item(self._owner_item(kebele=None))

    def test_owner_requires_certificate_image(self):
        with self.assertRaisesRegex(ValueError, "certificate"):
            _validate_raw_land_item(self._owner_item(land_certificate_image=None))

    def test_non_owner_requires_positive_area_but_not_kebele_or_certificate(self):
        _validate_raw_land_item(
            {
                "ownership_type": "tenant",
                "total_land_area": 0.5,
                "land_id": "LAND-2",
            }
        )

    def test_non_owner_rejects_missing_area(self):
        with self.assertRaisesRegex(ValueError, "total_land_area greater than 0"):
            _validate_raw_land_item({"ownership_type": "tenant", "total_land_area": None, "land_id": "LAND-2"})

    def test_non_owner_missing_land_id_warns_but_does_not_raise(self):
        _validate_raw_land_item({"ownership_type": "crop_sharing", "total_land_area": 0.5})

    def test_map_land_information_raises_for_owner_missing_certificate(self):
        with self.assertRaisesRegex(ValueError, "certificate"):
            map_land_information([self._owner_item(land_certificate_image=None)])

    def test_normalize_ownership_maps_rental_to_tenant(self):
        self.assertEqual(_normalize_ownership_for_validation("rental"), "tenant")

    def test_normalize_ownership_maps_crop_sharing_to_crop_share(self):
        self.assertEqual(_normalize_ownership_for_validation("crop_sharing"), "crop_share")

    def test_normalize_ownership_defaults_to_owner_when_missing(self):
        self.assertEqual(_normalize_ownership_for_validation(None), "owner")


if __name__ == "__main__":
    unittest.main()
