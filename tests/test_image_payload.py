import unittest
from pathlib import Path

from mavuno_import_api.image_payload import enrich_payload_images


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


if __name__ == "__main__":
    unittest.main()
