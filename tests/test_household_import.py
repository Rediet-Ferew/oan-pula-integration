import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest
from contextlib import ExitStack
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from mavuno_import_api.household_import import HouseholdImporter
from mavuno_import_api.odoo_direct_db import OdooDirectDatabase, _Writer
from mavuno_import_api.payload_mapper import normalize_payload
from tests.test_import_batch_validation import _valid_payload


class HouseholdMappingTests(unittest.TestCase):
    def test_member_references_survive_mapping(self):
        result = normalize_payload({
            "household": {"is_household_head": True},
            "additional_farmers": [{"source_metadata": {"farm_id": "child-1"}, "membership_reference_id": "m-1"}],
            "other_household_members": [{"reference_id": "m-2", "names": {"english_full_name": "Child Name"}}],
        })
        self.assertEqual(result["hh_is_household_head"], "yes")
        self.assertEqual(result["additional_farmers"][0]["mavuno_source_metadata"]["farm_id"], "child-1")
        self.assertEqual(result["other_household_members"][0]["membership_reference_id"], "m-2")

    def test_identity_key_does_not_depend_on_member_order(self):
        importer = HouseholdImporter(Mock())
        member = {"name": "Child Name", "gender": "female", "birthdate": "2018-01-01"}
        self.assertEqual(importer._member_key(member, 10, farmer=False),
                         importer._member_key(deepcopy(member), 10, farmer=False))
        self.assertNotEqual(importer._member_key(member, 10, farmer=False),
                            importer._member_key(member, 11, farmer=False))
        member["membership_reference_id"] = "child-1"
        corrected = dict(member, name="Corrected Name")
        self.assertEqual(importer._member_key(member, 10, farmer=False),
                         importer._member_key(corrected, 10, farmer=False))

    def test_identity_locks_are_sorted_and_deduplicated(self):
        importer = HouseholdImporter(Mock())
        importer._lock = Mock()
        importer.lock_identities({"uid": "123456789012", "additional_farmers": [{"uid": "1234 5678 9012"}]})
        importer._lock.assert_called_once_with("mavuno:individual:uid:1234 5678 9012")


# Run against an isolated PostgreSQL database, never against a production schema.
# Each test uses a uniquely named isolated schema, removed after the test.
@unittest.skipUnless(os.getenv("MAVUNO_TEST_POSTGRES_DSN"), "Set MAVUNO_TEST_POSTGRES_DSN for PostgreSQL integration tests")
class HouseholdPostgresTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.connection = psycopg.connect(os.environ["MAVUNO_TEST_POSTGRES_DSN"])
        self.addCleanup(self.connection.close)
        self.schema = "mavuno_test_" + uuid.uuid4().hex
        def cleanup_schema():
            self.connection.rollback()
            self.connection.autocommit = True
            self.connection.execute(f'DROP SCHEMA "{self.schema}" CASCADE')
        self.addCleanup(cleanup_schema)
        self.connection.execute(f'CREATE SCHEMA "{self.schema}"')
        self.connection.execute(f'SET search_path TO "{self.schema}"')
        with self.connection.cursor() as cur:
            cur.execute('''
                CREATE TABLE res_partner (
                    id serial PRIMARY KEY, company_id integer DEFAULT 1, name text, complete_name text,
                    given_name text, family_name text, gf_name_eng text, gender text,
                    first_name_amh text, family_name_amh text, gf_name_amh text,
                    first_name_other text, family_name_other text, gf_name_other text,
                    birthdate date, birthdate_ec text, is_group boolean DEFAULT FALSE,
                    is_registrant boolean DEFAULT TRUE, is_company boolean DEFAULT FALSE,
                    active boolean DEFAULT TRUE, disabled timestamp, state text DEFAULT 'draft',
                    is_farmer text, hh_is_household_head text, kind integer, registration_date date,
                    region integer, zone integer, woreda integer, kebele integer, "primary_Language" integer,
                    enumerator_id integer, rec_import_source integer, commercial_partner_id integer,
                    additional_g2p_info jsonb, z_ind_grp_num_individuals integer,
                    create_date timestamp, write_date timestamp
                );
                CREATE TABLE g2p_group_kind (id serial PRIMARY KEY, name text, create_date timestamp, write_date timestamp);
                CREATE TABLE g2p_group_membership_kind (
                    id serial PRIMARY KEY, name text, is_unique boolean, create_date timestamp, write_date timestamp
                );
                CREATE TABLE g2p_group_membership (
                    id serial PRIMARY KEY, "group" integer REFERENCES res_partner, individual integer REFERENCES res_partner,
                    start_date timestamp, ended_date timestamp, status text, is_ended boolean,
                    create_date timestamp, write_date timestamp
                );
                CREATE TABLE g2p_group_membership_g2p_group_membership_kind_rel (
                    g2p_group_membership_id integer REFERENCES g2p_group_membership,
                    g2p_group_membership_kind_id integer REFERENCES g2p_group_membership_kind,
                    UNIQUE (g2p_group_membership_id, g2p_group_membership_kind_id)
                );
                CREATE TABLE g2p_id_type (id serial PRIMARY KEY, name text);
                INSERT INTO g2p_id_type (name) VALUES ('Mavuno Farmer ID'), ('UID'), ('RID'), ('FAN');
                CREATE TABLE g2p_reg_id (
                    id serial PRIMARY KEY, partner_id integer REFERENCES res_partner, id_type integer REFERENCES g2p_id_type,
                    value text, status text, create_date timestamp, write_date timestamp
                );
                CREATE TABLE g2p_import_source (id serial PRIMARY KEY, code text, name text);
            ''')
        self.connection.commit()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        # Ancillary farmer/location/image behavior is tested separately. Household
        # and membership SQL, identity lookup, IDs and transaction boundaries are real.
        def values(writer, payload):
            return {
                "name": payload.get("name", "Farmer Name"), "complete_name": payload.get("name", "Farmer Name"),
                "hh_is_household_head": payload["hh_is_household_head"],
                "is_farmer": payload.get("is_farmer", "yes"),
                "region": 1, "zone": 2, "woreda": 3, "kebele": 4,
                "enumerator_id": 5, "rec_import_source": 6,
            }
        self.stack.enter_context(patch.object(_Writer, "_partner_values", values))
        for name in ("upsert_phones", "upsert_land", "upsert_crops", "upsert_livestock", "replace_many2many", "enqueue_farmer_id_generation"):
            self.stack.enter_context(patch.object(_Writer, name))
        self.stack.enter_context(patch.object(_Writer, "_gender_value_exists", return_value=True))
        # OdooDirectDatabase owns the transaction, but keep the test connection open.
        connection = self.connection
        class ConnectionContext:
            def __enter__(self): return connection
            def __exit__(self, *args): return False
        self.db = OdooDirectDatabase.__new__(OdooDirectDatabase)
        self.db.settings = SimpleNamespace(odoo_rpc_configured=False, import_update_fields="all", import_allow_updates=True)
        self.db._connect = lambda: ConnectionContext()

    def query(self, sql, params=()):
        with self.connection.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall()

    def payload(self):
        return _valid_payload(
            additional_farmers=[_valid_payload(
                name="Additional Farmer", uid="1234 5678 9012", hh_is_household_head="no",
                mavuno_source_metadata={}, household_relationship="Wife", membership_reference_id="wife-1",
            )],
            other_household_members=[{
                "name": "Child Family Name", "name_amharic": "ልጅ የቤተሰብ ስም",
                "gender": "female", "birthdate": "2018-01-01", "household_relationship": "Daughter",
                "membership_reference_id": "child-1", "is_farmer": "no",
            }],
        )

    def test_creates_household_and_all_supplied_members_and_roles(self):
        original = self.payload()
        payload = deepcopy(original)
        result = self.db.import_farmer(payload)
        self.assertEqual(payload, original)
        self.assertEqual(len(result.member_farmers), 1)
        self.assertEqual(self.query("SELECT COUNT(*) FROM res_partner"), [(4,)])
        roles = self.query('''SELECT k.name FROM g2p_group_membership_kind k
            JOIN g2p_group_membership_g2p_group_membership_kind_rel r ON r.g2p_group_membership_kind_id=k.id ORDER BY k.name''')
        self.assertEqual(roles, [("Daughter",), ("Head",), ("Wife - Head",)])
        self.assertEqual(self.query("SELECT region, zone, woreda, kebele, enumerator_id, z_ind_grp_num_individuals FROM res_partner WHERE is_group"), [(1, 2, 3, 4, 5, 3)])
        self.assertEqual(self.query("SELECT is_farmer, hh_is_household_head, birthdate FROM res_partner WHERE name='Child Family Name'")[0][:2], ("no", "no"))

    def test_retry_reuses_household_people_memberships_and_role_links(self):
        first = self.db.import_farmer(self.payload())
        second = self.db.import_farmer(self.payload())
        self.assertEqual(first.partner_id, second.partner_id)
        self.assertEqual(self.query("SELECT COUNT(*) FROM res_partner"), [(4,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM g2p_group_membership"), [(3,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM g2p_group_membership_g2p_group_membership_kind_rel"), [(3,)])

    def test_no_household_for_non_head(self):
        self.db.import_farmer(_valid_payload(hh_is_household_head="no"))
        self.assertEqual(self.query("SELECT COUNT(*) FROM res_partner WHERE is_group"), [(0,)])

    def test_failure_rolls_back_every_person_household_and_membership(self):
        payload = self.payload()
        payload["other_household_members"][0]["household_relationship"] = "Head"
        with self.assertRaisesRegex(ValueError, "cannot be household heads"):
            self.db.import_farmer(payload)
        self.assertEqual(self.query("SELECT COUNT(*) FROM res_partner"), [(0,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM g2p_group_membership"), [(0,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM g2p_reg_id"), [(0,)])

    def test_duplicate_person_in_payload_is_rejected(self):
        payload = self.payload()
        payload["other_household_members"] *= 2
        with self.assertRaisesRegex(ValueError, "same individual"):
            self.db.import_farmer(payload)
        self.assertEqual(self.query("SELECT COUNT(*) FROM res_partner"), [(0,)])

    def test_cannot_attach_member_to_second_household(self):
        self.db.import_farmer(self.payload())
        other_head = self.payload()
        other_head.update(uid="5555 6666 7777", mavuno_source_metadata={"farm_id": "another-head"})
        with self.assertRaisesRegex(ValueError, "already belongs to another household"):
            self.db.import_farmer(other_head)
        self.assertEqual(self.query("SELECT COUNT(*) FROM res_partner"), [(4,)])

    def test_conflicting_head_is_rejected(self):
        result = self.db.import_farmer(self.payload())
        self.query("UPDATE res_partner SET hh_is_household_head='yes' WHERE id=%s RETURNING id", (result.member_farmers[0][0],))
        self.connection.commit()
        with self.assertRaisesRegex(ValueError, "another individual marked as head"):
            self.db.import_farmer(self.payload())

    def test_partial_update_excluding_household_does_not_create_household(self):
        self.db.import_farmer(_valid_payload(hh_is_household_head="no"))
        self.db.settings.import_update_fields = "names"
        self.db.import_farmer(self.payload())
        self.assertEqual(self.query("SELECT COUNT(*) FROM res_partner WHERE is_group"), [(0,)])

    def test_updates_disabled_does_not_create_household_for_existing_person(self):
        self.db.import_farmer(_valid_payload(hh_is_household_head="no"))
        result = self.db.import_farmer(self.payload(), allow_updates=False)
        self.assertTrue(result.skipped)
        self.assertEqual(self.query("SELECT COUNT(*) FROM res_partner WHERE is_group"), [(0,)])

    def test_concurrent_retries_create_one_household(self):
        import psycopg
        barrier = Barrier(2)
        def submit():
            db = OdooDirectDatabase.__new__(OdooDirectDatabase)
            db.settings = self.db.settings
            db._connect = lambda: psycopg.connect(
                os.environ["MAVUNO_TEST_POSTGRES_DSN"],
                options=f"-c search_path={self.schema} -c lock_timeout=5000",
            )
            barrier.wait(timeout=5)
            return db.import_farmer(self.payload())
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit) for _ in range(2)]
            results = [future.result(timeout=15) for future in futures]
        self.assertEqual(results[0].partner_id, results[1].partner_id)
        self.assertEqual(self.query("SELECT COUNT(*) FROM res_partner"), [(4,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM g2p_group_membership"), [(3,)])
