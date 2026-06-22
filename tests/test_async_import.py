import sys
import types
import unittest
from types import SimpleNamespace

from mavuno_import_api import main
from mavuno_import_api.database import ImageActionRecord
from mavuno_import_api.import_processor import _format_image_action_error, _image_error_summary
from mavuno_import_api.schemas import MavunoBatchImportRequest


class _FakeDatabase:
    def __init__(self):
        self.inserted = []
        self.schema_ensured = False

    def ensure_intake_schema(self):
        self.schema_ensured = True

    def insert_intake_record(self, **kwargs):
        self.inserted.append(kwargs)
        return SimpleNamespace(id=len(self.inserted))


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
