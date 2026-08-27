"""Inspect exactly what the land-information processor pipeline computes
from a raw payload before it reaches Odoo — verifies field mapping, not
just that the code doesn't crash.

Run with:  uv run python repro_land_info_mapping.py
"""
from types import SimpleNamespace

from mavuno_import_api import import_processor

RAW_RECORD = {
    "farm_id": "ET-api-valid10-farm-20260625-001",
    "record_id": "mavuno-land-update-20260629-001",
    "national_id": {"type": "fan", "value": "FAN-API-VALID10-001"},
    "land_information": [
        {
            "land_id": "LAND-API-UPDATE-20260629-001",
            "ownership_type": "owner",
            "total_land_area": 2.75,
            "kebele": "Kela Guda",
            "certificate": True,
            "narlais_match": True,
            "land_certificate_image": "https://example.test/certificate.webp",
        }
    ],
}


class FakeDatabase:
    def ensure_intake_schema(self):
        pass

    def get_intake_record(self, intake_id):
        return SimpleNamespace(
            id=intake_id,
            batch_reference="repro-batch",
            import_xmlid="import.xmlid",
            record_id=RAW_RECORD["record_id"],
            write_target="odoo_direct_land_information",
            raw_record=RAW_RECORD,
            raw_payload=RAW_RECORD,
            status="queued",
            retry_count=0,
        )

    def update_intake_record(self, intake_id, **kwargs):
        pass

    def insert_image_action(self, **kwargs):
        return SimpleNamespace(id=1)


class InspectingOdooDirectDatabase:
    """Records exactly what the processor computed and handed to Odoo."""

    def __init__(self, settings):
        pass

    def update_land_information(self, *, farm_id, national_id_fields, land_information_ids):
        print("farm_id passed to Odoo layer:")
        print(f"  {farm_id!r}\n")
        print("national_id_fields passed to Odoo layer:")
        for key, value in national_id_fields.items():
            print(f"  {key}: {value!r}")
        print()
        print("land_information_ids (mapped) passed to Odoo layer:")
        for item in land_information_ids:
            for key, value in item.items():
                print(f"  {key}: {value!r}")
            print()
        return SimpleNamespace(partner_id=1, partner_name="Test Farmer", status="success")


FAKE_SETTINGS = SimpleNamespace(
    import_write_target="odoo_direct",
    image_fetch_enabled=False,
    import_retry_enabled=True,
    import_max_retries=3,
    import_retry_backoff_seconds=30,
    import_retry_backoff_max_seconds=300,
    cleanup_enabled=False,
)

print("=== Raw input from client ===")
for item in RAW_RECORD["land_information"]:
    for key, value in item.items():
        print(f"  {key}: {value!r}")
print()

print("=== What the processor pipeline actually computed ===")
import_processor.OdooDirectDatabase = InspectingOdooDirectDatabase
result = import_processor._process_land_information_intake_record(
    database=FakeDatabase(),
    intake=FakeDatabase().get_intake_record(1),
    raw_record=RAW_RECORD,
    settings=FAKE_SETTINGS,
)
print("\n=== Final ProcessRecordResult ===")
print(result)
