import unittest
from unittest.mock import Mock

from mavuno_import_api.odoo_direct_db import _Writer


class LocationCodeMatchingTests(unittest.TestCase):
    def cursor(self, matches=()):
        cursor = Mock()
        cursor.fetchone.return_value = None
        cursor.fetchall.return_value = list(matches)
        return cursor

    def test_fallback_normalizes_numeric_codes_for_all_location_tables(self):
        for table in ("g2p_region", "g2p_zone", "g2p_woreda", "g2p_kebele"):
            for value in ("ET040608", "et040608", "040608", "40608", " ET0040608 "):
                with self.subTest(table=table, value=value):
                    cursor = self.cursor([(42,)])
                    self.assertEqual(_Writer(cursor)._resolve_lookup(table, value), 42)
                    query, params = cursor.execute.call_args.args
                    self.assertIn(f"FROM {table}", query)
                    self.assertEqual(params, ("40608",))

    def test_exact_match_takes_priority_without_fallback(self):
        cursor = self.cursor([(42,), (43,)])
        cursor.fetchone.return_value = (10,)
        self.assertEqual(_Writer(cursor)._resolve_lookup("g2p_woreda", "ET040608"), 10)
        cursor.execute.assert_called_once()
        cursor.fetchall.assert_not_called()

    def test_fallback_keeps_parent_filter(self):
        cursor = self.cursor([(42,)])
        result = _Writer(cursor)._resolve_lookup(
            "g2p_woreda", "ET040608", parent_column="zone", parent_id=7
        )
        self.assertEqual(result, 42)
        query, params = cursor.execute.call_args.args
        self.assertIn("AND zone = %s", query)
        self.assertEqual(params, ("40608", 7))

    def test_unmatched_child_keeps_existing_error(self):
        with self.assertRaisesRegex(ValueError, "does not belong to the resolved parent"):
            _Writer(self.cursor())._resolve_required_location(
                "g2p_kebele", "kebele", "ET040608", parent_column="woreda", parent_id=7
            )

    def test_ambiguous_fallback_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Ambiguous location code"):
            _Writer(self.cursor([(42,), (43,)]))._resolve_lookup("g2p_zone", "ET040608")

    def test_names_and_other_lookup_tables_are_not_normalized(self):
        for table, value in (("g2p_region", "Oromia"), ("g2p_zone", "ET04-A"),
                             ("g2p_hh_income", "ET040608")):
            with self.subTest(table=table, value=value):
                cursor = self.cursor()
                self.assertIsNone(_Writer(cursor)._resolve_lookup(table, value))
                cursor.execute.assert_called_once()

    def test_zero_code_is_not_normalized_to_empty_string(self):
        cursor = self.cursor([(42,)])
        self.assertEqual(_Writer(cursor)._resolve_lookup("g2p_region", "ET000"), 42)
        self.assertEqual(cursor.execute.call_args.args[1], ("0",))
