import unittest
from types import SimpleNamespace

from fastapi import HTTPException

from mavuno_import_api import main


class ApiKeyAuthTests(unittest.TestCase):
    def setUp(self):
        self.original_settings = main.settings

    def tearDown(self):
        main.settings = self.original_settings

    def test_auth_is_disabled_when_no_key_and_not_required(self):
        main.settings = SimpleNamespace(api_key="", auth_required=False)

        self.assertIsNone(main.require_api_key())

    def test_valid_api_key_is_accepted(self):
        main.settings = SimpleNamespace(api_key="secret", auth_required=True)

        self.assertIsNone(main.require_api_key("secret"))

    def test_missing_api_key_is_rejected(self):
        main.settings = SimpleNamespace(api_key="secret", auth_required=True)

        with self.assertRaises(HTTPException) as context:
            main.require_api_key()

        self.assertEqual(context.exception.status_code, 401)

    def test_required_auth_without_configured_key_fails_closed(self):
        main.settings = SimpleNamespace(api_key="", auth_required=True)

        with self.assertRaises(HTTPException) as context:
            main.require_api_key("secret")

        self.assertEqual(context.exception.status_code, 500)


if __name__ == "__main__":
    unittest.main()
