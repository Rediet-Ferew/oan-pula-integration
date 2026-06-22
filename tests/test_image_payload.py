import unittest
from pathlib import Path

from mavuno_import_api.image_payload import (
    ImageProcessingError,
    enrich_payload_images,
    remove_existing_land_certificate_images,
)


class ImagePayloadTests(unittest.TestCase):
    def test_enriches_survey_and_land_image_data_urls(self):
        data_url = "data:image/png;base64,aGVsbG8="
        payload = {
            "survey_images": [{"label": "farmer_photo", "url": data_url}],
            "farmer": {
                "production": {
                    "land_information": [
                        {
                            "land_id": "LAND-1",
                            "land_certificate_image": data_url,
                        }
                    ]
                }
            },
        }

        enriched = enrich_payload_images(payload, timeout_seconds=1, max_bytes=100)

        image = enriched["survey_images"][0]
        self.assertEqual(image["content_type"], "image/png")
        self.assertEqual(image["data_base64"], "aGVsbG8=")
        self.assertEqual(image["filename"], "image.png")

        certificate = enriched["farmer"]["production"]["land_information"][0]["land_certificate_image"]
        self.assertEqual(certificate["content_type"], "image/png")
        self.assertEqual(certificate["data_base64"], "aGVsbG8=")

    def test_enriches_local_file_paths(self):
        image_path = Path(__file__).resolve().parents[1] / "images" / "MAY 9 HEADER (1).png"
        payload = {
            "survey_images": [{"label": "farmer_photo", "url": str(image_path)}],
            "farmer": {
                "production": {
                    "land_information": [
                        {
                            "land_id": "LAND-1",
                            "land_certificate_image": str(image_path),
                        }
                    ]
                }
            },
        }

        enriched = enrich_payload_images(payload, timeout_seconds=1, max_bytes=2 * 1024 * 1024)

        image = enriched["survey_images"][0]
        self.assertEqual(image["filename"], "MAY 9 HEADER (1).png")
        self.assertEqual(image["content_type"], "image/png")
        self.assertTrue(image["data_base64"])

        certificate = enriched["farmer"]["production"]["land_information"][0]["land_certificate_image"]
        self.assertEqual(certificate["filename"], "MAY 9 HEADER (1).png")
        self.assertEqual(certificate["content_type"], "image/png")
        self.assertTrue(certificate["data_base64"])

    def test_removes_existing_land_certificate_images_before_fetch(self):
        payload = {
            "farmer": {
                "production": {
                    "land_information": [
                        {
                            "land_id": "LAND-1",
                            "land_certificate_image": "https://example.test/cert-1.jpg",
                            "total_land_area": 2,
                        },
                        {
                            "land_id": "LAND-2",
                            "land_certificate_image": "https://example.test/cert-2.jpg",
                        },
                    ]
                }
            }
        }

        cleaned = remove_existing_land_certificate_images(payload, {"LAND-1"})

        lands = cleaned["farmer"]["production"]["land_information"]
        self.assertNotIn("land_certificate_image", lands[0])
        self.assertEqual(lands[0]["total_land_area"], 2)
        self.assertEqual(lands[1]["land_certificate_image"], "https://example.test/cert-2.jpg")
        self.assertIn("land_certificate_image", payload["farmer"]["production"]["land_information"][0])

    def test_image_fetch_error_includes_context(self):
        payload = {
            "farmer": {
                "production": {
                    "land_information": [
                        {
                            "land_id": "LAND-ERR",
                            "land_certificate_image": "ftp://example.test/cert.jpg",
                        }
                    ]
                }
            }
        }

        with self.assertRaises(ImageProcessingError) as raised:
            enrich_payload_images(payload, timeout_seconds=1, max_bytes=100)

        message = str(raised.exception)
        self.assertIn("Image processing failed during fetch", message)
        self.assertIn("label=land_certificate", message)
        self.assertIn("land_id=LAND-ERR", message)
        self.assertIn("source=ftp://example.test/cert.jpg", message)


if __name__ == "__main__":
    unittest.main()
