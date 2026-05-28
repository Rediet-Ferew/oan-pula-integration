import json
import unittest
from pathlib import Path

from pydantic import ValidationError

from mavuno_import_api.schemas import MavunoBatchImportRequest


class BatchRequestSchemaTests(unittest.TestCase):
    def test_accepts_direct_batch_request_shape(self):
        payload = {
            "batch_reference": "direct-batch",
            "chunk_size": 1,
            "stop_on_error": False,
            "records": [{"record_id": "r-1", "payload": {"farmer": {}}}],
        }

        request = MavunoBatchImportRequest.model_validate(payload)

        self.assertEqual(request.batch_reference, "direct-batch")
        self.assertEqual(len(request.records), 1)

    def test_accepts_legacy_template_wrapper_shape(self):
        sample_path = Path(__file__).resolve().parents[1] / "mavuno_ati_sample_3farmer.json"
        payload = json.loads(sample_path.read_text(encoding="utf-8"))

        request = MavunoBatchImportRequest.model_validate(payload)

        self.assertEqual(request.batch_reference, "mavuno-batch-2026-04-16-001")
        self.assertEqual(len(request.records), 4)

    def test_rejects_more_than_ten_records(self):
        payload = {
            "batch_reference": "oversized-batch",
            "chunk_size": 10,
            "records": [{"record_id": f"r-{index}", "payload": {"farmer": {}}} for index in range(11)],
        }

        with self.assertRaises(ValidationError):
            MavunoBatchImportRequest.model_validate(payload)

    def test_rejects_chunk_size_above_ten(self):
        payload = {
            "batch_reference": "oversized-chunk",
            "chunk_size": 11,
            "records": [{"record_id": "r-1", "payload": {"farmer": {}}}],
        }

        with self.assertRaises(ValidationError):
            MavunoBatchImportRequest.model_validate(payload)


if __name__ == "__main__":
    unittest.main()
