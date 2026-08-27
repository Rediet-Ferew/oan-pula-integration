"""Local repro for the land-information intake KeyError('payload') bug.

Stubs the database and Odoo layers so nothing touches a real DB/Odoo/network.
Run with:  uv run python repro_land_info.py
"""
import traceback
from types import SimpleNamespace

from mavuno_import_api import import_processor

RAW_RECORD = {
    "farm_id": "ET-1fd8faf632a8312f-1",
    "record_id": "mavuno-ET-1fd8faf632a8312f-1",
    "national_id": {"type": "fan", "value": "3187041652013594"},
    "land_information": [
        {
            "kebele": None,
            "land_id": "040818019/06178",
            "certificate": None,
            "narlais_match": None,
            "ownership_type": "owner",
            "total_land_area": 0.4962,
            "land_certificate_image": "https://example.test/certificate.webp",
        }
    ],
}


class FakeDatabase:
    def __init__(self):
        self.updates = []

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
        self.updates.append(kwargs)

    def insert_image_action(self, **kwargs):
        return SimpleNamespace(id=1)


class FakeOdooDirectDatabase:
    def __init__(self, settings):
        pass

    def update_land_information(self, **kwargs):
        return SimpleNamespace(partner_id=1, partner_name="Test Farmer", status="success")


FAKE_SETTINGS = SimpleNamespace(
    import_write_target="odoo_direct",
    image_fetch_enabled=False,  # skip real HTTP fetch of the certificate URL
    import_retry_enabled=True,
    import_max_retries=3,
    import_retry_backoff_seconds=30,
    import_retry_backoff_max_seconds=300,
    cleanup_enabled=False,
)

print("=== Step 1: process_intake_record() as the worker actually calls it ===")
import_processor.MavunoDatabase = lambda settings: FakeDatabase()
import_processor.OdooDirectDatabase = FakeOdooDirectDatabase
try:
    result = import_processor.process_intake_record(1, settings=FAKE_SETTINGS)
    print(result)
except Exception:
    print("process_intake_record() raised uncaught (shouldn't happen — it has its own try/except):")
    traceback.print_exc()

print("\n=== Step 2: call _process_land_information_intake_record() directly for a real traceback ===")
try:
    intake = FakeDatabase().get_intake_record(2)
    direct_result = import_processor._process_land_information_intake_record(
        database=FakeDatabase(),
        intake=intake,
        raw_record=RAW_RECORD,
        settings=FAKE_SETTINGS,
    )
    print("SUCCESS — current code handles this record correctly:")
    print(direct_result)
except Exception:
    print("FAILED — real traceback below:")
    traceback.print_exc()
