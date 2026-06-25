import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mavuno_import_api.image_storage import (
    cache_land_certificate_for_retry,
    cleanup_cached_image,
    payload_with_cached_image,
)


class ImageRetryCacheTests(unittest.TestCase):
    def test_caches_land_certificate_without_storing_base64_in_payload(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = SimpleNamespace(
                image_retry_cache_enabled=True,
                image_retry_cache_root=tmpdir,
                image_retry_cache_keep_successful=False,
                image_local_storage_min_free_bytes=0,
                image_local_storage_min_free_inodes=0,
            )
            content = base64.b64encode(b"webp-bytes").decode("ascii")

            payload = cache_land_certificate_for_retry(
                settings,
                farmer_id="ET farmer/001",
                land_id="LAND/2026/001",
                certificate={
                    "filename": "certificate.webp",
                    "content_type": "application/octet-stream",
                    "content": content,
                },
            )

            self.assertNotIn("content", payload)
            self.assertNotIn("data_base64", payload)
            self.assertEqual(payload["content_type"], "image/webp")
            self.assertEqual(payload["local_content_type"], "image/webp")
            self.assertEqual(payload["local_file_size"], len(b"webp-bytes"))
            cached_path = Path(tmpdir) / payload["local_relative_path"]
            self.assertTrue(cached_path.exists())
            self.assertEqual(cached_path.read_bytes(), b"webp-bytes")

            loaded = payload_with_cached_image(settings, payload)

            self.assertEqual(base64.b64decode(loaded["data_base64"]), b"webp-bytes")
            self.assertEqual(loaded["content_type"], "image/webp")

            cleanup_cached_image(settings, payload)

            self.assertFalse(cached_path.exists())

    def test_disabled_cache_leaves_payload_unchanged(self):
        settings = SimpleNamespace(
            image_retry_cache_enabled=False,
            image_retry_cache_root="/tmp/not-used",
            image_retry_cache_keep_successful=False,
            image_local_storage_min_free_bytes=0,
            image_local_storage_min_free_inodes=0,
        )
        certificate = {"filename": "cert.jpg", "content": "abc"}

        self.assertIs(
            cache_land_certificate_for_retry(
                settings,
                farmer_id="farmer",
                land_id="land",
                certificate=certificate,
            ),
            certificate,
        )

    def test_vm_storage_enabled_uses_vm_root_even_without_retry_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = SimpleNamespace(
                image_retry_cache_enabled=False,
                image_retry_cache_root="/tmp/not-used",
                image_retry_cache_keep_successful=False,
                land_certificate_vm_storage_enabled=True,
                land_certificate_vm_storage_root=tmpdir,
                image_local_storage_min_free_bytes=0,
                image_local_storage_min_free_inodes=0,
            )
            content = base64.b64encode(b"certificate").decode("ascii")

            payload = cache_land_certificate_for_retry(
                settings,
                farmer_id="ET farmer/002",
                land_id="LAND/VM/002",
                certificate={"filename": "cert.jpg", "content": content},
            )

            cached_path = Path(tmpdir) / payload["local_relative_path"]
            self.assertTrue(cached_path.exists())
            self.assertEqual(cached_path.read_bytes(), b"certificate")

    def test_pre_write_check_rejects_low_disk_space(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = SimpleNamespace(
                image_retry_cache_enabled=False,
                image_retry_cache_root="/tmp/not-used",
                image_retry_cache_keep_successful=False,
                land_certificate_vm_storage_enabled=True,
                land_certificate_vm_storage_root=tmpdir,
                image_local_storage_min_free_bytes=1000,
                image_local_storage_min_free_inodes=0,
            )
            usage = SimpleNamespace(total=2000, used=1500, free=500)
            content = base64.b64encode(b"certificate").decode("ascii")

            with patch("mavuno_import_api.image_storage.shutil.disk_usage", return_value=usage):
                with self.assertRaisesRegex(OSError, "Insufficient local image storage space"):
                    cache_land_certificate_for_retry(
                        settings,
                        farmer_id="farmer",
                        land_id="land",
                        certificate={"filename": "cert.jpg", "content": content},
                    )

    def test_pre_write_check_rejects_low_inodes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = SimpleNamespace(
                image_retry_cache_enabled=False,
                image_retry_cache_root="/tmp/not-used",
                image_retry_cache_keep_successful=False,
                land_certificate_vm_storage_enabled=True,
                land_certificate_vm_storage_root=tmpdir,
                image_local_storage_min_free_bytes=0,
                image_local_storage_min_free_inodes=10,
            )
            usage = SimpleNamespace(total=2000, used=100, free=1900)
            statvfs = SimpleNamespace(f_favail=1, f_files=100)
            content = base64.b64encode(b"certificate").decode("ascii")

            with patch("mavuno_import_api.image_storage.shutil.disk_usage", return_value=usage):
                with patch("mavuno_import_api.image_storage.os.statvfs", return_value=statvfs):
                    with self.assertRaisesRegex(OSError, "Insufficient local image storage inodes"):
                        cache_land_certificate_for_retry(
                            settings,
                            farmer_id="farmer",
                            land_id="land",
                            certificate={"filename": "cert.jpg", "content": content},
                        )

    def test_pre_write_check_logs_high_usage_alerts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = SimpleNamespace(
                image_retry_cache_enabled=False,
                image_retry_cache_root="/tmp/not-used",
                image_retry_cache_keep_successful=False,
                land_certificate_vm_storage_enabled=True,
                land_certificate_vm_storage_root=tmpdir,
                image_local_storage_min_free_bytes=0,
                image_local_storage_min_free_inodes=0,
                image_local_storage_alert_disk_percent=50,
                image_local_storage_alert_inode_percent=50,
            )
            usage = SimpleNamespace(total=1000, used=900, free=100)
            statvfs = SimpleNamespace(f_favail=10, f_files=100)
            content = base64.b64encode(b"certificate").decode("ascii")

            with patch("mavuno_import_api.image_storage.shutil.disk_usage", return_value=usage):
                with patch("mavuno_import_api.image_storage.os.statvfs", return_value=statvfs):
                    with self.assertLogs("mavuno_import_api.image_storage", level="WARNING") as logs:
                        cache_land_certificate_for_retry(
                            settings,
                            farmer_id="farmer",
                            land_id="land",
                            certificate={"filename": "cert.jpg", "content": content},
                        )

            messages = "\n".join(logs.output)
            self.assertIn("disk usage is high", messages)
            self.assertIn("inode usage is high", messages)


if __name__ == "__main__":
    unittest.main()
