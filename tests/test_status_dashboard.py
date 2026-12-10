import unittest
from types import SimpleNamespace
from unittest.mock import patch

from mavuno_import_api import main
from mavuno_import_api.database import MavunoDatabase
from mavuno_import_api.status_dashboard import render_status_dashboard


class _Cursor:
    def __init__(self, *, table_exists=True, rows=None):
        self.table_exists = table_exists
        self.rows = rows or []
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, query, params=None):
        self.queries.append((query, params))

    def fetchone(self):
        return ("mavuno_import_intake",) if self.table_exists else (None,)

    def fetchall(self):
        return self.rows


class _Connection:
    def __init__(self, cursor):
        self.cursor_instance = cursor

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def cursor(self):
        return self.cursor_instance


class StatusDashboardTests(unittest.TestCase):
    def test_status_counts_groups_database_rows(self):
        settings = SimpleNamespace(
            database_configured=True,
            database_table="mavuno_import_records",
            intake_table="mavuno_import_intake",
        )
        database = MavunoDatabase(settings)
        cursor = _Cursor(rows=[("failed", 2), ("success", 5)])
        database._connect = lambda: _Connection(cursor)

        result = database._status_counts(database.intake_table)

        self.assertEqual(result, {"total": 7, "counts": {"failed": 2, "success": 5}})
        self.assertEqual(cursor.queries[0], ("SELECT to_regclass(%s)", ('"mavuno_import_intake"',)))
        self.assertIn("GROUP BY status", cursor.queries[1][0])

    def test_status_counts_returns_empty_for_missing_table(self):
        settings = SimpleNamespace(
            database_configured=True,
            database_table="mavuno_import_records",
            intake_table="mavuno_import_intake",
        )
        database = MavunoDatabase(settings)
        cursor = _Cursor(table_exists=False)
        database._connect = lambda: _Connection(cursor)

        self.assertEqual(database._status_counts(database.intake_table), {"total": 0, "counts": {}})
        self.assertEqual(len(cursor.queries), 1)

    def test_summary_endpoint_returns_typed_aggregate_data(self):
        database = SimpleNamespace(
            status_summary=lambda: {
                "imports": {"total": 4, "counts": {"success": 3, "failed": 1}},
                "image_actions": {"total": 2, "counts": {"success": 2}},
                "staging_records": {"total": 0, "counts": {}},
            }
        )
        with patch.object(main, "_database", return_value=database):
            result = main.status_summary()

        self.assertEqual(result.imports.total, 4)
        self.assertEqual(result.imports.counts["failed"], 1)

    def test_dashboard_contains_status_sections_and_refresh(self):
        html = render_status_dashboard()

        self.assertIn("Import status", html)
        self.assertIn("Image actions", html)
        self.assertIn("/mavuno/status/summary", html)
        self.assertIn("processing", html)
        self.assertIn("retrying", html)
        self.assertIn("setInterval(refresh,30000)", html)


if __name__ == "__main__":
    unittest.main()
