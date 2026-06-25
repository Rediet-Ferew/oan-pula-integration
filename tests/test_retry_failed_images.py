import unittest
from types import SimpleNamespace
from unittest.mock import patch

from mavuno_import_api.database import ImageActionRecord
from mavuno_import_api.retry_failed_images import retry_failed_images


class _FakeDatabase:
    def __init__(self, settings):
        self.settings = settings
        self.updated = []
        self.deleted = []

    def list_recoverable_image_actions(self, **kwargs):
        return self.actions

    def update_image_action(self, action_id, **kwargs):
        self.updated.append((action_id, kwargs))

    def delete_image_action(self, action_id):
        self.deleted.append(action_id)


class _FakeOdoo:
    def __init__(self, settings):
        self.settings = settings
        self.attached = []

    def attach_land_certificate_image(self, **kwargs):
        self.attached.append(kwargs)
        return SimpleNamespace(storage_file_id=99, land_information_id=77)


class RetryFailedImagesTests(unittest.TestCase):
    def test_retries_failed_land_certificate_action(self):
        fake_database = _FakeDatabase(SimpleNamespace())
        fake_database.actions = [
            ImageActionRecord(
                id=12,
                partner_id=34,
                target_model="g2p_land_information",
                target_key="LAND-1",
                image_label="land_certificate",
                image_payload={"filename": "cert.jpg", "content": "abc"},
            )
        ]
        fake_odoo = _FakeOdoo(SimpleNamespace())

        with patch("mavuno_import_api.retry_failed_images.get_settings", return_value=SimpleNamespace()):
            with patch("mavuno_import_api.retry_failed_images.MavunoDatabase", return_value=fake_database):
                with patch("mavuno_import_api.retry_failed_images.OdooDirectDatabase", return_value=fake_odoo):
                    counts = retry_failed_images(
                        limit=1,
                        sleep_seconds=0,
                        statuses=["failed"],
                        delete_on_success=True,
                    )

        self.assertEqual(counts["success"], 1)
        self.assertEqual(counts["deleted"], 1)
        self.assertEqual(fake_odoo.attached[0]["partner_id"], 34)
        self.assertEqual(fake_odoo.attached[0]["land_id"], "LAND-1")
        self.assertEqual(fake_database.updated[0][0], 12)
        self.assertEqual(fake_database.updated[0][1]["status"], "success")
        self.assertEqual(fake_database.updated[0][1]["storage_file_id"], 99)
        self.assertEqual(fake_database.deleted, [12])

    def test_skips_action_without_stored_image_content(self):
        fake_database = _FakeDatabase(SimpleNamespace())
        fake_database.actions = [
            ImageActionRecord(
                id=13,
                partner_id=34,
                target_model="g2p_land_information",
                target_key="LAND-1",
                image_label="land_certificate",
                image_payload={"filename": "cert.jpg", "url": "https://example.test/cert.jpg"},
            )
        ]
        fake_odoo = _FakeOdoo(SimpleNamespace())

        with patch("mavuno_import_api.retry_failed_images.get_settings", return_value=SimpleNamespace()):
            with patch("mavuno_import_api.retry_failed_images.MavunoDatabase", return_value=fake_database):
                with patch("mavuno_import_api.retry_failed_images.OdooDirectDatabase", return_value=fake_odoo):
                    counts = retry_failed_images(limit=1, sleep_seconds=0, statuses=["failed"])

        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(fake_odoo.attached, [])
        self.assertEqual(fake_database.updated[0][1]["status"], "failed")
        self.assertIn("no content/data_base64", fake_database.updated[0][1]["error"])


if __name__ == "__main__":
    unittest.main()
