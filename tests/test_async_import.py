import sys
import types
import unittest
from types import SimpleNamespace

from mavuno_import_api import main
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


if __name__ == "__main__":
    unittest.main()
