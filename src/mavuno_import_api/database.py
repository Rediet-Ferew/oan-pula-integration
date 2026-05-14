from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import json
import re

from .config import Settings


_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class StoredRecord:
    id: int
    record_id: str | None
    full_name: str | None


class MavunoDatabase:
    def __init__(self, settings: Settings):
        self.settings = settings
        if not settings.database_configured:
            raise RuntimeError("DATABASE_URL or DATABASE_NAME must be set.")
        self.table = _quote_identifier(settings.database_table)

    def health_check(self) -> None:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()

    def ensure_schema(self) -> None:
        if not self.settings.database_create_tables:
            return

        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {self.table} (
                        id BIGSERIAL PRIMARY KEY,
                        batch_reference TEXT,
                        import_xmlid TEXT,
                        record_id TEXT,
                        raw_payload JSONB NOT NULL,
                        mapped_payload JSONB NOT NULL,
                        given_name TEXT,
                        family_name TEXT,
                        gf_name_eng TEXT,
                        full_name TEXT,
                        phone TEXT,
                        gender TEXT,
                        region TEXT,
                        zone TEXT,
                        woreda TEXT,
                        kebele TEXT,
                        uid TEXT,
                        rid TEXT,
                        odk_reference_id TEXT,
                        status TEXT NOT NULL DEFAULT 'stored',
                        error TEXT,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
                cursor.execute(
                    f"""
                    CREATE INDEX IF NOT EXISTS {self.table.strip('"')}_record_id_idx
                    ON {self.table} (record_id)
                    """
                )
                cursor.execute(
                    f"""
                    CREATE INDEX IF NOT EXISTS {self.table.strip('"')}_odk_reference_id_idx
                    ON {self.table} (odk_reference_id)
                    """
                )
            connection.commit()

    def insert_record(
        self,
        *,
        batch_reference: str | None,
        import_xmlid: str | None,
        record_id: str | None,
        raw_payload: dict[str, Any],
        mapped_payload: dict[str, Any],
    ) -> StoredRecord:
        self.ensure_schema()
        extracted = _extract_columns(mapped_payload)

        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    INSERT INTO {self.table} (
                        batch_reference,
                        import_xmlid,
                        record_id,
                        raw_payload,
                        mapped_payload,
                        given_name,
                        family_name,
                        gf_name_eng,
                        full_name,
                        phone,
                        gender,
                        region,
                        zone,
                        woreda,
                        kebele,
                        uid,
                        rid,
                        odk_reference_id
                    )
                    VALUES (
                        %(batch_reference)s,
                        %(import_xmlid)s,
                        %(record_id)s,
                        %(raw_payload)s::jsonb,
                        %(mapped_payload)s::jsonb,
                        %(given_name)s,
                        %(family_name)s,
                        %(gf_name_eng)s,
                        %(full_name)s,
                        %(phone)s,
                        %(gender)s,
                        %(region)s,
                        %(zone)s,
                        %(woreda)s,
                        %(kebele)s,
                        %(uid)s,
                        %(rid)s,
                        %(odk_reference_id)s
                    )
                    RETURNING id, record_id, full_name
                    """,
                    {
                        "batch_reference": batch_reference,
                        "import_xmlid": import_xmlid,
                        "record_id": record_id,
                        "raw_payload": json.dumps(raw_payload),
                        "mapped_payload": json.dumps(mapped_payload),
                        **extracted,
                    },
                )
                row = cursor.fetchone()
            connection.commit()

        return StoredRecord(id=row[0], record_id=row[1], full_name=row[2])

    def _connect(self):
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("psycopg is not installed. Install project dependencies first.") from exc

        return psycopg.connect(self.settings.database_url)


def _extract_columns(payload: dict[str, Any]) -> dict[str, Any]:
    phones = payload.get("phone_ids") or []
    phone = None
    if phones and isinstance(phones[0], dict):
        phone = phones[0].get("phone_no")

    return {
        "given_name": payload.get("given_name"),
        "family_name": payload.get("family_name"),
        "gf_name_eng": payload.get("gf_name_eng"),
        "full_name": payload.get("name"),
        "phone": phone,
        "gender": payload.get("gender"),
        "region": payload.get("region"),
        "zone": payload.get("zone"),
        "woreda": payload.get("woreda"),
        "kebele": payload.get("kebele"),
        "uid": payload.get("uid"),
        "rid": payload.get("rid"),
        "odk_reference_id": payload.get("odk_reference_id"),
    }


def _quote_identifier(identifier: str) -> str:
    if not _IDENTIFIER_RE.match(identifier):
        raise ValueError(f"Invalid database table name: {identifier}")
    return f'"{identifier}"'
