"""Isolated test of create_storage_file_direct() against a real DB/MinIO backend.

Does NOT touch any g2p_land_information row - it only creates one storage_file
row and uploads one tiny test image to whatever storage_backend is configured.

Run with:  uv run python repro_direct_storage_write.py
"""
import base64
from types import SimpleNamespace

import psycopg

from mavuno_import_api.odoo_direct_db import _Writer

DATABASE_URL = "postgresql://postgres:1212rere@127.0.0.1:5434/odoo_dev"

SETTINGS = SimpleNamespace(
    odoo_filestore_root="/home/odoo-user/.local/share/Odoo/filestore", odoo_rpc_configured=False
)

# A real, valid 1x1 transparent PNG (67 bytes decoded).
TEST_PNG_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)

certificate = {
    "filename": "direct_write_test.png",
    "data_base64": TEST_PNG_BASE64,
}

print(f"Connecting to {DATABASE_URL.split('@')[1]} ...")
connection = psycopg.connect(DATABASE_URL)
try:
    with connection.cursor() as cursor:
        helper = _Writer(cursor, settings=SETTINGS)
        try:
            backend = helper._storage_backend_config()
            print("storage_backend config:")
            for key, value in backend.items():
                if key in ("aws_access_key_id", "aws_secret_access_key"):
                    print(f"  {key}: {'<set>' if value else '<empty>'}")
                else:
                    print(f"  {key}: {value!r}")

            storage_file_id = helper.create_storage_file_direct(certificate, partner_id=None)
            connection.commit()
            print(f"\nSUCCESS - created storage_file id={storage_file_id}")
        except Exception as exc:
            connection.rollback()
            print(f"\nFAILED - {type(exc).__name__}: {exc}")
            raise
finally:
    connection.close()
