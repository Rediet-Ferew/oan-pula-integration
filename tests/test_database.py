import unittest
from types import SimpleNamespace

from mavuno_import_api.database import IMAGE_ACTION_SCHEMA_LOCK_KEY, MavunoDatabase, _extract_columns, _quote_identifier


class _FakeCursor:
    def __init__(self):
        self.queries = []
        self.rowcount = 7
        self.rows = []

    def execute(self, query, params=None):
        self.queries.append((query, params))

    def fetchall(self):
        return self.rows


class _FakeConnection:
    def __init__(self):
        self.cursor_instance = _FakeCursor()
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def cursor(self):
        return self.cursor_instance

    def commit(self):
        self.committed = True


class _FakeCursorContext(_FakeCursor):
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False


class _FakeConnectionContext(_FakeConnection):
    def __init__(self):
        self.cursor_instance = _FakeCursorContext()
        self.committed = False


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

    def test_image_action_schema_uses_advisory_lock_before_ddl(self):
        settings = SimpleNamespace(
            database_configured=True,
            database_table="mavuno_import_records",
            intake_table="mavuno_import_intake",
            database_create_tables=True,
        )
        database = MavunoDatabase(settings)
        connection = _FakeConnectionContext()
        database._connect = lambda: connection

        database.ensure_image_action_schema()

        self.assertEqual(
            connection.cursor_instance.queries[0],
            ("SELECT pg_advisory_xact_lock(%s)", (IMAGE_ACTION_SCHEMA_LOCK_KEY,)),
        )
        self.assertIn("CREATE TABLE IF NOT EXISTS", connection.cursor_instance.queries[1][0])
        self.assertTrue(connection.committed)

    def test_intake_schema_adds_retry_metadata_columns(self):
        settings = SimpleNamespace(
            database_configured=True,
            database_table="mavuno_import_records",
            intake_table="mavuno_import_intake",
            database_create_tables=True,
        )
        database = MavunoDatabase(settings)
        connection = _FakeConnectionContext()
        database._connect = lambda: connection

        database.ensure_intake_schema()

        queries = "\n".join(query for query, _params in connection.cursor_instance.queries)
        self.assertIn("ADD COLUMN IF NOT EXISTS retry_count", queries)
        self.assertIn("ADD COLUMN IF NOT EXISTS retryable", queries)
        self.assertIn("ADD COLUMN IF NOT EXISTS last_retry_at", queries)
        self.assertIn("ADD COLUMN IF NOT EXISTS next_retry_at", queries)
        self.assertTrue(connection.committed)

    def test_cleanup_processed_payloads_compacts_heavy_json_columns(self):
        settings = SimpleNamespace(
            database_configured=True,
            database_table="mavuno_import_records",
            intake_table="mavuno_import_intake",
            database_create_tables=True,
        )
        database = MavunoDatabase(settings)
        connection = _FakeConnectionContext()
        database._connect = lambda: connection

        counts = database.cleanup_processed_payloads(retention_days=0, limit=25)

        queries = "\n".join(query for query, _params in connection.cursor_instance.queries)
        self.assertEqual(counts["intake"], 7)
        self.assertEqual(counts["records"], 7)
        self.assertEqual(counts["image_actions"], 7)
        self.assertEqual(counts["skipped_updates"], 7)
        self.assertIn("raw_record = jsonb_build_object", queries)
        self.assertIn("enriched_payload = NULL", queries)
        self.assertIn("action.status IN ('success', 'skipped', 'failed')", queries)
        self.assertIn("NOT (action.image_payload ? '_cleanup')", queries)
        self.assertIn("raw_payload = jsonb_build_object", queries)
        self.assertTrue(connection.committed)

    def test_list_recoverable_image_actions_filters_failed_land_certificates(self):
        settings = SimpleNamespace(
            database_configured=True,
            database_table="mavuno_import_records",
            intake_table="mavuno_import_intake",
            database_create_tables=True,
        )
        database = MavunoDatabase(settings)
        connection = _FakeConnectionContext()
        connection.cursor_instance.rows = [
            (
                12,
                34,
                "g2p_land_information",
                "LAND-1",
                "land_certificate",
                {"filename": "cert.jpg", "content": "abc"},
            )
        ]
        database._connect = lambda: connection

        actions = database.list_recoverable_image_actions(
            statuses=["failed"],
            limit=10,
            record_id="record-1",
            partner_id=34,
        )

        query, params = next(
            (query, params)
            for query, params in connection.cursor_instance.queries
            if "FROM" in query and "mavuno_import_image_actions" in query
        )
        self.assertIn("status = ANY", query)
        self.assertIn("target_model = 'g2p_land_information'", query)
        self.assertIn("image_label = 'land_certificate'", query)
        self.assertIn("record_id = %(record_id)s", query)
        self.assertEqual(params["statuses"], ["failed"])
        self.assertEqual(params["record_id"], "record-1")
        self.assertEqual(params["partner_id"], 34)
        self.assertEqual(actions[0].id, 12)
        self.assertEqual(actions[0].target_key, "LAND-1")

    def test_delete_image_action_deletes_by_id(self):
        settings = SimpleNamespace(
            database_configured=True,
            database_table="mavuno_import_records",
            intake_table="mavuno_import_intake",
            database_create_tables=True,
        )
        database = MavunoDatabase(settings)
        connection = _FakeConnectionContext()
        database._connect = lambda: connection

        database.delete_image_action(12)

        self.assertIn("DELETE FROM", connection.cursor_instance.queries[0][0])
        self.assertEqual(connection.cursor_instance.queries[0][1], (12,))
        self.assertTrue(connection.committed)


if __name__ == "__main__":
    unittest.main()
