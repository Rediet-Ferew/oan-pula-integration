import unittest

from mavuno_import_api.database import _extract_columns, _quote_identifier


class DatabaseMappingTests(unittest.TestCase):
    def test_extract_columns_from_mapped_payload(self):
        columns = _extract_columns(
            {
                "given_name": "A",
                "family_name": "ANAGATU",
                "gf_name_eng": "KILO",
                "name": "A ANAGATU KILO MELEMO",
                "phone_ids": [{"phone_no": "251936107974", "phone_type": "primary"}],
                "gender": "male",
                "region": "Oromia",
                "zone": "Jimma",
                "woreda": "Mana",
                "kebele": "Kela Guda",
                "uid": "123",
                "rid": None,
                "odk_reference_id": "ET-123",
            }
        )

        self.assertEqual(columns["given_name"], "A")
        self.assertEqual(columns["family_name"], "ANAGATU")
        self.assertEqual(columns["gf_name_eng"], "KILO")
        self.assertEqual(columns["full_name"], "A ANAGATU KILO MELEMO")
        self.assertEqual(columns["phone"], "251936107974")
        self.assertEqual(columns["region"], "Oromia")

    def test_quote_identifier_rejects_unsafe_table_names(self):
        self.assertEqual(_quote_identifier("mavuno_import_records"), '"mavuno_import_records"')

        with self.assertRaises(ValueError):
            _quote_identifier("mavuno_import_records; drop table res_partner")


if __name__ == "__main__":
    unittest.main()
