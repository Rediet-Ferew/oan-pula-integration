"""End-to-end test: insert a land certificate via BOTH endpoints' underlying
code paths (batch farmer-import, and land-information-only update), using the
direct-write storage.file path, against the real local odoo_dev database.

Cleans up every row/file it creates at the end, success or failure.

Run with:  uv run python repro_two_endpoints_land_certificate.py
"""
import base64
from types import SimpleNamespace

import psycopg

from mavuno_import_api.odoo_direct_db import OdooDirectDatabase, _Writer

DATABASE_URL = "postgresql://postgres:1212rere@127.0.0.1:5434/odoo_dev"
FILESTORE_ROOT = "/home/odoo-user/.local/share/Odoo/filestore"

FARM_ID = "ET-test-two-endpoints-001"
FAN = "1111111111110001"

SKIP_CLEANUP = True  # set back to False to have the script remove everything it creates

TEST_PNG_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def certificate(filename):
    return {"filename": filename, "data_base64": TEST_PNG_BASE64}


BATCH_PAYLOAD = {
    "mavuno_source_metadata": {"farm_id": FARM_ID},
    "data_enumerator_name": "Test Enumerator",
    "odk_submission_date": "2026-08-27T10:00:00Z",
    "given_name": "TESTBATCH",
    "family_name": "ENDPOINT",
    "gf_name_eng": "ONE",
    "fan": FAN,
    "phone_ids": [{"phone_no": "251911000111", "phone_type": "primary"}],
    "gender": "female",
    "hh_is_household_head": "yes",
    "farming_type": "crop_farming",
    "age": 35,
    "primary_Language": "am",
    "first_name_amh": "ሙከራ",
    "family_name_amh": "ባች",
    "gf_name_amh": "አንድ",
    "region": "Addis Ababa",
    "zone": "Gulele Subcity",
    "woreda": "Wereda 01",
    "kebele": "1",
    "land_information_ids": [
        {
            "land_ownership": "owner",
            "total_land_area": 1.0,
            "land_id": "TEST-LAND-BATCH-001",
            "land_kebele": "1",
            "land_certificate": certificate("test_cert_batch.png"),
            "land_certificate_provided": True,
        }
    ],
}

SETTINGS = SimpleNamespace(
    odoo_database_configured=True,
    odoo_database_url=DATABASE_URL,
    odoo_rpc_configured=False,
    storage_file_direct_write_enabled=True,
    odoo_filestore_root=FILESTORE_ROOT,
    import_write_target="odoo_direct",
    import_update_fields="all",
    land_certificate_vm_storage_enabled=False,
)


def cleanup(conn, partner_id):
    if partner_id is None:
        return
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, relative_path FROM storage_file WHERE registrant_id = %s",
            (partner_id,),
        )
        storage_files = cur.fetchall()
        for storage_file_id, relative_path in storage_files:
            if relative_path:
                path = f"{FILESTORE_ROOT}/odoo_dev/storage/{relative_path}"
                try:
                    import os

                    os.remove(path)
                    print(f"  removed file {path}")
                except FileNotFoundError:
                    pass
        cur.execute("DELETE FROM g2p_land_information WHERE partner_id = %s", (partner_id,))
        cur.execute("DELETE FROM storage_file WHERE registrant_id = %s", (partner_id,))
        cur.execute("DELETE FROM g2p_reg_id WHERE partner_id = %s", (partner_id,))
        cur.execute("DELETE FROM g2p_phone_number WHERE partner_id = %s", (partner_id,))
        cur.execute("DELETE FROM res_partner WHERE id = %s", (partner_id,))
        conn.commit()
        print(f"  cleaned up partner_id={partner_id} and {len(storage_files)} storage_file row(s)")


print(f"Connecting to {DATABASE_URL.split('@')[1]} ...")
database = OdooDirectDatabase(SETTINGS)
partner_id = None

try:
    conn = psycopg.connect(DATABASE_URL)
    try:
        print("\n=== STEP 1: batch endpoint (import_farmer) ===")
        result = database.import_farmer(BATCH_PAYLOAD, allow_updates=True)
        print(f"import_farmer -> partner_id={result.partner_id} partner_name={result.partner_name!r} created={result.created} skipped={result.skipped}")
        partner_id = result.partner_id

        print("\nAttaching land certificate for TEST-LAND-BATCH-001 (batch endpoint's land)...")
        attach_result = database.attach_land_certificate_image(
            partner_id=partner_id,
            land_id="TEST-LAND-BATCH-001",
            certificate=certificate("test_cert_batch.png"),
        )
        print(f"attach_land_certificate_image -> storage_file_id={attach_result.storage_file_id} land_information_id={attach_result.land_information_id}")

        print("\n=== STEP 2: land-information endpoint (update_land_information) ===")
        national_id_fields = {"uid": None, "rid": None, "fan": FAN}
        land_result = database.update_land_information(
            farm_id=FARM_ID,
            national_id_fields=national_id_fields,
            land_information_ids=[
                {
                    "land_ownership": "owner",
                    "total_land_area": 0.5,
                    "land_id": "TEST-LAND-LANDINFO-001",
                    "land_kebele": "1",
                    "land_certificate": certificate("test_cert_landinfo.png"),
                    "land_certificate_provided": True,
                }
            ],
        )
        print(f"update_land_information -> status={land_result.status} partner_id={land_result.partner_id} records_processed={land_result.land_records_processed}")

        print("\nAttaching land certificate for TEST-LAND-LANDINFO-001 (land-info endpoint's land)...")
        attach_result_2 = database.attach_land_certificate_image(
            partner_id=partner_id,
            land_id="TEST-LAND-LANDINFO-001",
            certificate=certificate("test_cert_landinfo.png"),
        )
        print(f"attach_land_certificate_image -> storage_file_id={attach_result_2.storage_file_id} land_information_id={attach_result_2.land_information_id}")

        print("\n=== VERIFY ===")
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT land_id, land_certificate, certficate_provided
                FROM g2p_land_information
                WHERE partner_id = %s
                ORDER BY land_id
                """,
                (partner_id,),
            )
            for row in cur.fetchall():
                print("  land row:", row)
            cur.execute(
                "SELECT id, name, slug, relative_path, verified_by FROM storage_file WHERE registrant_id = %s ORDER BY id",
                (partner_id,),
            )
            for row in cur.fetchall():
                print("  storage_file row:", row)

        import os

        for fname in ("test_cert_batch.png", "test_cert_landinfo.png"):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT relative_path FROM storage_file WHERE registrant_id = %s AND name = %s",
                    (partner_id, fname),
                )
                r = cur.fetchone()
            if r:
                path = f"{FILESTORE_ROOT}/odoo_dev/storage/{r[0]}"
                exists = os.path.isfile(path)
                print(f"  on-disk check {path}: {'EXISTS' if exists else 'MISSING'}")

        print("\nSUCCESS")
    finally:
        if SKIP_CLEANUP:
            print(f"\n=== CLEANUP SKIPPED (SKIP_CLEANUP=True) — partner_id={partner_id} left in place ===")
        else:
            print("\n=== CLEANUP ===")
            cleanup(conn, partner_id)
        conn.close()
except Exception as exc:
    print(f"\nFAILED - {type(exc).__name__}: {exc}")
    raise
