import sys
import types
import unittest
from types import SimpleNamespace

from mavuno_import_api import main
from mavuno_import_api.database import ImageActionRecord
from mavuno_import_api.import_processor import _format_image_action_error, _image_error_summary
from mavuno_import_api.schemas import MavunoBatchImportRequest, MavunoLandInformationBatchUpdateRequest


class _FakeDatabase:
    def __init__(self):
        self.inserted = []
        self.schema_ensured = False
        self.updated_actions = []

    def ensure_intake_schema(self):
        self.schema_ensured = True

    def insert_intake_record(self, **kwargs):
        self.inserted.append(kwargs)
        return SimpleNamespace(id=len(self.inserted))

    def update_image_action(self, action_id, **kwargs):
        self.updated_actions.append((action_id, kwargs))


class _FakeOdoo:
    def __init__(self):
        self.attached = []

    def attach_land_certificate_image(self, **kwargs):
        self.attached.append(kwargs)
        return SimpleNamespace(storage_file_id=99)


class AsyncImportQueueTests(unittest.TestCase):
    def setUp(self):
        self.original_settings = main.settings
        self.original_database = main._database
        self.original_tasks_module = sys.modules.get("mavuno_import_api.tasks")

    def tearDown(self):
        main.settings = self.original_settings
        main._database = self.original_database
        if self.original_tasks_module is None:
            sys.modules.pop("mavuno_import_api.tasks", None)
        else:
            sys.modules["mavuno_import_api.tasks"] = self.original_tasks_module

    def test_queue_batch_import_stores_records_and_enqueues_tasks(self):
        delayed_ids = []
        fake_tasks = types.ModuleType("mavuno_import_api.tasks")
        fake_tasks.process_intake_record_task = SimpleNamespace(delay=delayed_ids.append)
        sys.modules["mavuno_import_api.tasks"] = fake_tasks

        database = _FakeDatabase()
        main._database = lambda: database
        main.settings = SimpleNamespace(
            import_write_target="odoo_direct",
            intake_table="mavuno_import_intake",
        )
        request = MavunoBatchImportRequest.model_validate(
            {
                "batch_reference": "async-test",
                "chunk_size": 1,
                "records": [
                    {
                        "record_id": "r-1",
                        "payload": {"farmer": {"reference_id": "ET-1"}},
                    }
                ],
            }
        )

        response = main._queue_batch_import(request, "import.xmlid")

        self.assertTrue(database.schema_ensured)
        self.assertEqual(database.inserted[0]["status"], "queued")
        self.assertEqual(database.inserted[0]["record_id"], "r-1")
        self.assertEqual(delayed_ids, [1])
        self.assertEqual(response.queued, 1)
        self.assertEqual(response.failed, 0)
        self.assertEqual(response.chunks[0].results[0].status, "queued")
        self.assertEqual(response.chunks[0].results[0].intake_id, 1)

    def test_queue_land_information_batch_uses_land_write_target(self):
        delayed_ids = []
        fake_tasks = types.ModuleType("mavuno_import_api.tasks")
        fake_tasks.process_intake_record_task = SimpleNamespace(delay=delayed_ids.append)
        sys.modules["mavuno_import_api.tasks"] = fake_tasks

        database = _FakeDatabase()
        main._database = lambda: database
        main.settings = SimpleNamespace(
            mavuno_import_xmlid="import.xmlid",
            intake_table="mavuno_import_intake",
        )
        request = MavunoLandInformationBatchUpdateRequest.model_validate(
            {
                "batch_reference": "land-async-test",
                "chunk_size": 1,
                "records": [
                    {
                        "record_id": "land-1",
                        "farm_id": "ET-land-farm",
                        "national_id": {"type": "fan", "value": "FAN-1"},
                        "land_information": [{"land_id": "LAND-1"}],
                    }
                ],
            }
        )

        response = main._queue_land_information_batch(request)

        self.assertEqual(database.inserted[0]["write_target"], "odoo_direct_land_information")
        self.assertEqual(database.inserted[0]["raw_record"]["farm_id"], "ET-land-farm")
        self.assertEqual(delayed_ids, [1])
        self.assertEqual(response.queued, 1)
        self.assertEqual(response.failed, 0)
        self.assertEqual(response.chunks[0].results[0].status, "queued")

    def test_image_action_error_includes_attach_context(self):
        action = ImageActionRecord(
            id=12,
            partner_id=34,
            target_model="g2p_land_information",
            target_key="LAND-1",
            image_label="land_certificate",
            image_payload={
                "filename": "certificate.jpg",
                "url": "https://example.test/certificate.jpg",
            },
        )

        message = _format_image_action_error(action, RuntimeError("Odoo XML-RPC failed"))

        self.assertIn("Image processing failed during attach", message)
        self.assertIn("action_id=12", message)
        self.assertIn("label=land_certificate", message)
        self.assertIn("target_key=LAND-1", message)
        self.assertIn("partner_id=34", message)
        self.assertIn("filename=certificate.jpg", message)
        self.assertIn("reason=Odoo XML-RPC failed", message)

    def test_vm_storage_mode_marks_land_certificate_action_success_without_odoo_attachment(self):
        database = _FakeDatabase()
        odoo = _FakeOdoo()
        settings = SimpleNamespace(land_certificate_vm_storage_enabled=True)
        action = ImageActionRecord(
            id=12,
            partner_id=34,
            target_model="g2p_land_information",
            target_key="LAND-1",
            image_label="land_certificate",
            image_payload={"filename": "certificate.jpg", "local_relative_path": "farmer/LAND-1.jpg"},
        )

        counts = main._process_image_actions([action], database=database, direct_database=odoo, settings=settings)

        self.assertEqual(counts["processed"], 1)
        self.assertEqual(odoo.attached, [])
        self.assertEqual(database.updated_actions[0][0], 12)
        self.assertEqual(database.updated_actions[0][1]["status"], "success")

    def test_image_error_summary_is_written_to_task_result_context(self):
        errors = [
            "Image processing failed during attach; action_id=1; reason=first",
            "Image processing failed during attach; action_id=2; reason=second",
            "Image processing failed during attach; action_id=3; reason=third",
            "Image processing failed during attach; action_id=4; reason=fourth",
        ]

        summary = _image_error_summary(errors)

        self.assertIn("4 image action(s) failed", summary)
        self.assertIn("action_id=1", summary)
        self.assertIn("action_id=3", summary)
        self.assertIn("1 more image errors", summary)


if __name__ == "__main__":
    unittest.main()
