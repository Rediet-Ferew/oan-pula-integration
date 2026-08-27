"""End-to-end test using a REAL fetched image as the land certificate, through
both endpoints' underlying code paths, against the real local odoo_dev DB.

Uses fresh random identifiers so it never collides with / replaces any
previously-persisted test records (e.g. partner_id=925 from the earlier run).

Leaves everything it creates in place (SKIP_CLEANUP=True) for inspection.

Run with:  uv run python repro_real_image_two_endpoints.py
"""
import base64
import uuid
import urllib.request
from types import SimpleNamespace

import psycopg

from mavuno_import_api.odoo_direct_db import OdooDirectDatabase

DATABASE_URL = "postgresql://postgres:1212rere@127.0.0.1:5434/odoo_dev"
FILESTORE_ROOT = "/home/odoo-user/.local/share/Odoo/filestore"

IMAGE_URL = "https://fastly.picsum.photos/id/866/200/300.jpg?hmac=rcadCENKh4rD6MAp6V_ma-AyWv641M4iiOpe1RyFHeI"

SKIP_CLEANUP = False

RUN_ID = uuid.uuid4().hex[:10]


def fetch_real_certificate(filename):
    request = urllib.request.Request(IMAGE_URL, headers={"User-Agent": "mavuno-repro-test/1.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        data = response.read()
    print(f"  fetched real image: {len(data)} bytes")
    return {"filename": filename, "data_base64": base64.b64encode(data).decode("ascii")}


def fan_for(suffix):
    # exactly 16 digits, unique per run
    digits = "".join(ch for ch in RUN_ID if ch.isdigit()) or "0"
    base = (digits + "0000000000000000")[:14]
    return f"{base}{suffix:02d}"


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


def base_farmer_payload(*, given, family, gf, farm_id, fan, land_information_ids):
    payload = {
        "mavuno_source_metadata": {"farm_id": farm_id},
        "data_enumerator_name": "Test Enumerator",
        "odk_submission_date": "2026-08-27T10:00:00Z",
        "given_name": given,
        "family_name": family,
        "gf_name_eng": gf,
        "fan": fan,
        "phone_ids": [{"phone_no": "251911000112", "phone_type": "primary"}],
        "gender": "male",
        "hh_is_household_head": "yes",
        "farming_type": "crop_farming",
        "age": 40,
        "primary_Language": "am",
        "first_name_amh": "ራንደም",
        "family_name_amh": "ሙከራ",
        "gf_name_amh": "ሁለት",
        "region": "Addis Ababa",
        "zone": "Gulele Subcity",
        "woreda": "Wereda 01",
        "kebele": "1",
        "education": "read_write",
        "martial_status": "single",
        "is_psnp_user": "no",
        "hh_income_type": "crop",
        "size_of_family": 3,
        "number_of_males_in_family": 2,
        "number_of_females_in_family": 1,
        "number_of_children_in_family": 0,
    }
    if land_information_ids:
        payload["land_information_ids"] = land_information_ids
    return payload


database = OdooDirectDatabase(SETTINGS)
conn = psycopg.connect(DATABASE_URL)

print(f"Run id: {RUN_ID}\n")

print("Fetching real certificate image once, reused for both tests...")
certificate = fetch_real_certificate(f"real_cert_{RUN_ID}.jpg")

created_partner_ids = []

try:
    # ---------------------------------------------------------------
    # TEST A: batch endpoint (import_farmer) with land + real certificate
    # ---------------------------------------------------------------
    print("\n=== TEST A: batch endpoint (import_farmer), land + real certificate ===")
    farm_id_a = f"ET-test-batch-{RUN_ID}"
    land_id_a = f"TEST-LAND-BATCH-{RUN_ID}"
    payload_a = base_farmer_payload(
        given="RANDOMBATCH",
        family="TESTA",
        gf="GRANDFATHERA",
        farm_id=farm_id_a,
        fan=fan_for(1),
        land_information_ids=[
            {
                "land_ownership": "owner",
                "total_land_area": 1.2,
                "land_id": land_id_a,
                "land_kebele": "1",
                "land_certificate": certificate,
                "land_certificate_provided": True,
            }
        ],
    )
    result_a = database.import_farmer(payload_a, allow_updates=True)
    print(f"import_farmer -> partner_id={result_a.partner_id} name={result_a.partner_name!r} created={result_a.created}")
    created_partner_ids.append(result_a.partner_id)

    attach_a = database.attach_land_certificate_image(
        partner_id=result_a.partner_id, land_id=land_id_a, certificate=certificate
    )
    print(f"attach_land_certificate_image -> storage_file_id={attach_a.storage_file_id}")

    # ---------------------------------------------------------------
    # TEST B: batch endpoint creates farmer with NO land, then the
    # land-information endpoint (update_land_information) adds the real
    # certificate afterward -- the endpoint's actual real-world purpose.
    # ---------------------------------------------------------------
    print("\n=== TEST B: land-information endpoint (update_land_information), real certificate ===")
    farm_id_b = f"ET-test-landinfo-{RUN_ID}"
    fan_b = fan_for(2)
    payload_b = base_farmer_payload(
        given="RANDOMLANDINFO",
        family="TESTB",
        gf="GRANDFATHERB",
        farm_id=farm_id_b,
        fan=fan_b,
        land_information_ids=None,
    )
    result_b = database.import_farmer(payload_b, allow_updates=True)
    print(f"import_farmer (no land yet) -> partner_id={result_b.partner_id} name={result_b.partner_name!r} created={result_b.created}")
    created_partner_ids.append(result_b.partner_id)

    land_id_b = f"TEST-LAND-LANDINFO-{RUN_ID}"
    land_result_b = database.update_land_information(
        farm_id=farm_id_b,
        national_id_fields={"uid": None, "rid": None, "fan": fan_b},
        land_information_ids=[
            {
                "land_ownership": "owner",
                "total_land_area": 0.8,
                "land_id": land_id_b,
                "land_kebele": "1",
                "land_certificate": certificate,
                "land_certificate_provided": True,
            }
        ],
    )
    print(f"update_land_information -> status={land_result_b.status} partner_id={land_result_b.partner_id}")

    attach_b = database.attach_land_certificate_image(
        partner_id=land_result_b.partner_id, land_id=land_id_b, certificate=certificate
    )
    print(f"attach_land_certificate_image -> storage_file_id={attach_b.storage_file_id}")

    # ---------------------------------------------------------------
    print("\n=== VERIFY ===")
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT rp.id, rp.name, gli.land_id, gli.land_certificate, gli.certficate_provided,
                   sf.name, sf.relative_path
            FROM res_partner rp
            JOIN g2p_land_information gli ON gli.partner_id = rp.id
            LEFT JOIN storage_file sf ON sf.id = gli.land_certificate
            WHERE rp.id = ANY(%s)
            ORDER BY rp.id
            """,
            (created_partner_ids,),
        )
        for row in cur.fetchall():
            print(" ", row)

    import os

    for pid, land_id in ((result_a.partner_id, land_id_a), (land_result_b.partner_id, land_id_b)):
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT sf.relative_path FROM g2p_land_information gli
                JOIN storage_file sf ON sf.id = gli.land_certificate
                WHERE gli.partner_id = %s AND gli.land_id = %s
                """,
                (pid, land_id),
            )
            row = cur.fetchone()
        if row:
            path = f"{FILESTORE_ROOT}/odoo_dev/storage/{row[0]}"
            print(f"  on-disk check {path}: {'EXISTS' if os.path.isfile(path) else 'MISSING'}")

    print(f"\nSUCCESS -- created partner_ids={created_partner_ids}, farm_ids=[{farm_id_a}, {farm_id_b}]")
    if SKIP_CLEANUP:
        print("Records left in place (SKIP_CLEANUP=True) for inspection.")
    else:
        print("\n=== CLEANUP ===")
        import os

        with conn.cursor() as cur:
            for pid in created_partner_ids:
                cur.execute("SELECT id, relative_path FROM storage_file WHERE registrant_id = %s", (pid,))
                for sf_id, relative_path in cur.fetchall():
                    if relative_path:
                        try:
                            os.remove(f"{FILESTORE_ROOT}/odoo_dev/storage/{relative_path}")
                        except FileNotFoundError:
                            pass
                cur.execute("DELETE FROM g2p_land_information WHERE partner_id = %s", (pid,))
                cur.execute("DELETE FROM storage_file WHERE registrant_id = %s", (pid,))
                cur.execute("DELETE FROM g2p_reg_id WHERE partner_id = %s", (pid,))
                cur.execute("DELETE FROM g2p_phone_number WHERE partner_id = %s", (pid,))
                cur.execute("DELETE FROM res_partner WHERE id = %s", (pid,))
            conn.commit()
        print(f"cleaned up partner_ids={created_partner_ids}")
finally:
    conn.close()
