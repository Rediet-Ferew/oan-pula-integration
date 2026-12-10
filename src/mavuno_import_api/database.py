from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
import json
import re

from .config import Settings


_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SKIPPED_UPDATE_TABLE = "mavuno_import_skipped_updates"
IMAGE_ACTION_TABLE = "mavuno_import_image_actions"
IMAGE_ACTION_SCHEMA_LOCK_KEY = 778420901


@dataclass(frozen=True)
class StoredRecord:
    id: int
    record_id: str | None
    full_name: str | None


@dataclass(frozen=True)
class IntakeRecord:
    id: int


@dataclass(frozen=True)
class IntakePayloadRecord:
    id: int
    batch_reference: str | None
    import_xmlid: str | None
    record_id: str | None
    write_target: str | None
    raw_record: dict[str, Any]
    raw_payload: dict[str, Any]
    status: str
    retry_count: int = 0


@dataclass(frozen=True)
class SkippedUpdateRecord:
    id: int


@dataclass(frozen=True)
class ImageActionRecord:
    id: int
    partner_id: int | None
    target_model: str
    target_key: str | None
    image_label: str
    image_payload: dict[str, Any]
    local_relative_path: str | None = None
    local_file_size: int | None = None
    local_checksum: str | None = None
    local_content_type: str | None = None


class MavunoDatabase:
    def __init__(self, settings: Settings):
        self.settings = settings
        if not settings.database_configured:
            raise RuntimeError("DATABASE_URL or DATABASE_NAME must be set.")
        self.table = _quote_identifier(settings.database_table)
        self.intake_table = _quote_identifier(settings.intake_table)
        self.skipped_update_table = _quote_identifier(SKIPPED_UPDATE_TABLE)
        self.image_action_table = _quote_identifier(IMAGE_ACTION_TABLE)

    def health_check(self) -> None:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()

    def status_summary(self) -> dict[str, dict[str, Any]]:
        """Return aggregate lifecycle counts without exposing record payloads."""
        return {
            "imports": self._status_counts(self.intake_table),
            "image_actions": self._status_counts(self.image_action_table),
            "staging_records": self._status_counts(self.table),
        }

    def _status_counts(self, table: str) -> dict[str, Any]:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT to_regclass(%s)", (table,))
                if cursor.fetchone()[0] is None:
                    return {"total": 0, "counts": {}}
                cursor.execute(
                    f"""
                    SELECT status, COUNT(*)
                    FROM {table}
                    GROUP BY status
                    ORDER BY status
                    """
                )
                counts = {str(status): int(count) for status, count in cursor.fetchall()}
        return {"total": sum(counts.values()), "counts": counts}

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

    def ensure_intake_schema(self) -> None:
        if not self.settings.database_create_tables:
            return

        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {self.intake_table} (
                        id BIGSERIAL PRIMARY KEY,
                        batch_reference TEXT,
                        import_xmlid TEXT,
                        record_id TEXT,
                        write_target TEXT,
                        raw_record JSONB NOT NULL,
                        raw_payload JSONB NOT NULL,
                        enriched_payload JSONB,
                        mapped_payload JSONB,
                        status TEXT NOT NULL DEFAULT 'received',
                        error TEXT,
                        stored_record_id BIGINT,
                        partner_id BIGINT,
                        partner_name TEXT,
                        retry_count INTEGER NOT NULL DEFAULT 0,
                        retryable BOOLEAN NOT NULL DEFAULT FALSE,
                        last_retry_at TIMESTAMPTZ,
                        next_retry_at TIMESTAMPTZ,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        processed_at TIMESTAMPTZ
                    )
                    """
                )
                cursor.execute(
                    f"""
                    ALTER TABLE {self.intake_table}
                    ADD COLUMN IF NOT EXISTS retry_count INTEGER NOT NULL DEFAULT 0
                    """
                )
                cursor.execute(
                    f"""
                    ALTER TABLE {self.intake_table}
                    ADD COLUMN IF NOT EXISTS retryable BOOLEAN NOT NULL DEFAULT FALSE
                    """
                )
                cursor.execute(
                    f"""
                    ALTER TABLE {self.intake_table}
                    ADD COLUMN IF NOT EXISTS last_retry_at TIMESTAMPTZ
                    """
                )
                cursor.execute(
                    f"""
                    ALTER TABLE {self.intake_table}
                    ADD COLUMN IF NOT EXISTS next_retry_at TIMESTAMPTZ
                    """
                )
                cursor.execute(
                    f"""
                    CREATE INDEX IF NOT EXISTS {self.intake_table.strip('"')}_record_id_idx
                    ON {self.intake_table} (record_id)
                    """
                )
                cursor.execute(
                    f"""
                    CREATE INDEX IF NOT EXISTS {self.intake_table.strip('"')}_status_idx
                    ON {self.intake_table} (status)
                    """
                )
            connection.commit()

    def ensure_skipped_update_schema(self) -> None:
        if not self.settings.database_create_tables:
            return

        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {self.skipped_update_table} (
                        id BIGSERIAL PRIMARY KEY,
                        batch_reference TEXT,
                        import_xmlid TEXT,
                        record_id TEXT,
                        write_target TEXT,
                        matched_partner_id BIGINT,
                        matched_partner_name TEXT,
                        raw_payload JSONB NOT NULL,
                        mapped_payload JSONB NOT NULL,
                        status TEXT NOT NULL DEFAULT 'skipped_existing_partner',
                        reason TEXT,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
                cursor.execute(
                    f"""
                    CREATE INDEX IF NOT EXISTS {SKIPPED_UPDATE_TABLE}_record_id_idx
                    ON {self.skipped_update_table} (record_id)
                    """
                )
                cursor.execute(
                    f"""
                    CREATE INDEX IF NOT EXISTS {SKIPPED_UPDATE_TABLE}_matched_partner_id_idx
                    ON {self.skipped_update_table} (matched_partner_id)
                    """
                )
            connection.commit()

    def ensure_image_action_schema(self) -> None:
        if not self.settings.database_create_tables:
            return

        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", (IMAGE_ACTION_SCHEMA_LOCK_KEY,))
                cursor.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {self.image_action_table} (
                        id BIGSERIAL PRIMARY KEY,
                        batch_reference TEXT,
                        record_id TEXT,
                        intake_id BIGINT,
                        partner_id BIGINT,
                        target_model TEXT NOT NULL,
                        target_key TEXT,
                        image_label TEXT NOT NULL,
                        filename TEXT,
                        content_type TEXT,
                        image_payload JSONB NOT NULL,
                        local_relative_path TEXT,
                        local_file_size BIGINT,
                        local_checksum TEXT,
                        local_content_type TEXT,
                        status TEXT NOT NULL DEFAULT 'queued',
                        storage_file_id BIGINT,
                        error TEXT,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        processed_at TIMESTAMPTZ
                    )
                    """
                )
                cursor.execute(
                    f"""
                    ALTER TABLE {self.image_action_table}
                    ADD COLUMN IF NOT EXISTS local_relative_path TEXT
                    """
                )
                cursor.execute(
                    f"""
                    ALTER TABLE {self.image_action_table}
                    ADD COLUMN IF NOT EXISTS local_file_size BIGINT
                    """
                )
                cursor.execute(
                    f"""
                    ALTER TABLE {self.image_action_table}
                    ADD COLUMN IF NOT EXISTS local_checksum TEXT
                    """
                )
                cursor.execute(
                    f"""
                    ALTER TABLE {self.image_action_table}
                    ADD COLUMN IF NOT EXISTS local_content_type TEXT
                    """
                )
                cursor.execute(
                    f"""
                    CREATE INDEX IF NOT EXISTS {IMAGE_ACTION_TABLE}_status_idx
                    ON {self.image_action_table} (status)
                    """
                )
                cursor.execute(
                    f"""
                    CREATE INDEX IF NOT EXISTS {IMAGE_ACTION_TABLE}_partner_id_idx
                    ON {self.image_action_table} (partner_id)
                    """
                )
                cursor.execute(
                    f"""
                    CREATE INDEX IF NOT EXISTS {IMAGE_ACTION_TABLE}_record_id_idx
                    ON {self.image_action_table} (record_id)
                    """
                )
            connection.commit()

    def insert_image_action(
        self,
        *,
        batch_reference: str | None,
        record_id: str | None,
        intake_id: int | None,
        partner_id: int | None,
        target_model: str,
        target_key: str | None,
        image_label: str,
        image_payload: dict[str, Any],
        status: str = "queued",
    ) -> ImageActionRecord:
        self.ensure_image_action_schema()
        filename = image_payload.get("filename")
        content_type = image_payload.get("content_type")
        local_relative_path = image_payload.get("local_relative_path")
        local_file_size = image_payload.get("local_file_size")
        local_checksum = image_payload.get("local_checksum")
        local_content_type = image_payload.get("local_content_type")

        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    INSERT INTO {self.image_action_table} (
                        batch_reference,
                        record_id,
                        intake_id,
                        partner_id,
                        target_model,
                        target_key,
                        image_label,
                        filename,
                        content_type,
                        image_payload,
                        local_relative_path,
                        local_file_size,
                        local_checksum,
                        local_content_type,
                        status
                    )
                    VALUES (
                        %(batch_reference)s,
                        %(record_id)s,
                        %(intake_id)s,
                        %(partner_id)s,
                        %(target_model)s,
                        %(target_key)s,
                        %(image_label)s,
                        %(filename)s,
                        %(content_type)s,
                        %(image_payload)s::jsonb,
                        %(local_relative_path)s,
                        %(local_file_size)s,
                        %(local_checksum)s,
                        %(local_content_type)s,
                        %(status)s
                    )
                    RETURNING id, partner_id, target_model, target_key, image_label, image_payload,
                              local_relative_path, local_file_size, local_checksum, local_content_type
                    """,
                    {
                        "batch_reference": batch_reference,
                        "record_id": record_id,
                        "intake_id": intake_id,
                        "partner_id": partner_id,
                        "target_model": target_model,
                        "target_key": target_key,
                        "image_label": image_label,
                        "filename": filename,
                        "content_type": content_type,
                        "image_payload": json.dumps(image_payload),
                        "local_relative_path": local_relative_path,
                        "local_file_size": local_file_size,
                        "local_checksum": local_checksum,
                        "local_content_type": local_content_type,
                        "status": status,
                    },
                )
                row = cursor.fetchone()
            connection.commit()

        return ImageActionRecord(
            id=row[0],
            partner_id=row[1],
            target_model=row[2],
            target_key=row[3],
            image_label=row[4],
            image_payload=row[5],
            local_relative_path=row[6],
            local_file_size=row[7],
            local_checksum=row[8],
            local_content_type=row[9],
        )

    def update_image_action(
        self,
        action_id: int,
        *,
        status: str,
        storage_file_id: int | None = None,
        error: str | None = None,
    ) -> None:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    UPDATE {self.image_action_table}
                    SET status = %(status)s,
                        storage_file_id = COALESCE(%(storage_file_id)s, storage_file_id),
                        error = %(error)s,
                        updated_at = NOW(),
                        processed_at = NOW()
                    WHERE id = %(id)s
                    """,
                    {
                        "id": action_id,
                        "status": status,
                        "storage_file_id": storage_file_id,
                        "error": error,
                    },
                )
            connection.commit()

    def delete_image_action(self, action_id: int) -> None:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"DELETE FROM {self.image_action_table} WHERE id = %s",
                    (action_id,),
                )
            connection.commit()

    def list_recoverable_image_actions(
        self,
        *,
        statuses: list[str],
        limit: int,
        record_id: str | None = None,
        partner_id: int | None = None,
    ) -> list[ImageActionRecord]:
        self.ensure_image_action_schema()
        if not statuses:
            return []
        limit = max(1, limit)
        filters = [
            "status = ANY(%(statuses)s)",
            "target_model = 'g2p_land_information'",
            "image_label = 'land_certificate'",
            "partner_id IS NOT NULL",
            "target_key IS NOT NULL",
            "image_payload IS NOT NULL",
            "NOT (image_payload ? '_cleanup')",
        ]
        params: dict[str, Any] = {
            "statuses": statuses,
            "limit": limit,
        }
        if record_id:
            filters.append("record_id = %(record_id)s")
            params["record_id"] = record_id
        if partner_id:
            filters.append("partner_id = %(partner_id)s")
            params["partner_id"] = partner_id

        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    SELECT id, partner_id, target_model, target_key, image_label, image_payload,
                           local_relative_path, local_file_size, local_checksum, local_content_type
                    FROM {self.image_action_table}
                    WHERE {" AND ".join(filters)}
                    ORDER BY id
                    LIMIT %(limit)s
                    """,
                    params,
                )
                rows = cursor.fetchall()

        return [
            ImageActionRecord(
                id=row[0],
                partner_id=row[1],
                target_model=row[2],
                target_key=row[3],
                image_label=row[4],
                image_payload=row[5],
                local_relative_path=_row_value(row, 6),
                local_file_size=_row_value(row, 7),
                local_checksum=_row_value(row, 8),
                local_content_type=_row_value(row, 9),
            )
            for row in rows
        ]

    def insert_skipped_update(
        self,
        *,
        batch_reference: str | None,
        import_xmlid: str | None,
        record_id: str | None,
        write_target: str,
        matched_partner_id: int | None,
        matched_partner_name: str | None,
        raw_payload: dict[str, Any],
        mapped_payload: dict[str, Any],
        reason: str,
    ) -> SkippedUpdateRecord:
        self.ensure_skipped_update_schema()

        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    INSERT INTO {self.skipped_update_table} (
                        batch_reference,
                        import_xmlid,
                        record_id,
                        write_target,
                        matched_partner_id,
                        matched_partner_name,
                        raw_payload,
                        mapped_payload,
                        reason
                    )
                    VALUES (
                        %(batch_reference)s,
                        %(import_xmlid)s,
                        %(record_id)s,
                        %(write_target)s,
                        %(matched_partner_id)s,
                        %(matched_partner_name)s,
                        %(raw_payload)s::jsonb,
                        %(mapped_payload)s::jsonb,
                        %(reason)s
                    )
                    RETURNING id
                    """,
                    {
                        "batch_reference": batch_reference,
                        "import_xmlid": import_xmlid,
                        "record_id": record_id,
                        "write_target": write_target,
                        "matched_partner_id": matched_partner_id,
                        "matched_partner_name": matched_partner_name,
                        "raw_payload": json.dumps(raw_payload),
                        "mapped_payload": json.dumps(mapped_payload),
                        "reason": reason,
                    },
                )
                row = cursor.fetchone()
            connection.commit()

        return SkippedUpdateRecord(id=row[0])

    def insert_intake_record(
        self,
        *,
        batch_reference: str | None,
        import_xmlid: str | None,
        record_id: str | None,
        write_target: str,
        raw_record: dict[str, Any],
        raw_payload: dict[str, Any],
        status: str = "received",
    ) -> IntakeRecord:
        self.ensure_intake_schema()

        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    INSERT INTO {self.intake_table} (
                        batch_reference,
                        import_xmlid,
                        record_id,
                        write_target,
                        raw_record,
                        raw_payload,
                        status
                    )
                    VALUES (
                        %(batch_reference)s,
                        %(import_xmlid)s,
                        %(record_id)s,
                        %(write_target)s,
                        %(raw_record)s::jsonb,
                        %(raw_payload)s::jsonb,
                        %(status)s
                    )
                    RETURNING id
                    """,
                    {
                        "batch_reference": batch_reference,
                        "import_xmlid": import_xmlid,
                        "record_id": record_id,
                        "write_target": write_target,
                        "raw_record": json.dumps(raw_record),
                        "raw_payload": json.dumps(raw_payload),
                        "status": status,
                    },
                )
                row = cursor.fetchone()
            connection.commit()

        return IntakeRecord(id=row[0])

    def get_intake_record(self, intake_id: int) -> IntakePayloadRecord | None:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    SELECT id,
                           batch_reference,
                           import_xmlid,
                           record_id,
                           write_target,
                           raw_record,
                           raw_payload,
                           status,
                           retry_count
                    FROM {self.intake_table}
                    WHERE id = %s
                    """,
                    (intake_id,),
                )
                row = cursor.fetchone()

        if not row:
            return None
        return IntakePayloadRecord(
            id=row[0],
            batch_reference=row[1],
            import_xmlid=row[2],
            record_id=row[3],
            write_target=row[4],
            raw_record=row[5],
            raw_payload=row[6],
            status=row[7],
            retry_count=row[8],
        )

    def update_intake_record(
        self,
        intake_id: int,
        *,
        status: str,
        error: str | None = None,
        enriched_payload: dict[str, Any] | None = None,
        mapped_payload: dict[str, Any] | None = None,
        stored_record_id: int | None = None,
        partner_id: int | None = None,
        partner_name: str | None = None,
        retryable: bool | None = None,
        increment_retry_count: bool = False,
        next_retry_at: datetime | None = None,
        clear_retry_state: bool = False,
    ) -> None:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    UPDATE {self.intake_table}
                    SET status = %(status)s,
                        error = %(error)s,
                        enriched_payload = COALESCE(%(enriched_payload)s::jsonb, enriched_payload),
                        mapped_payload = COALESCE(%(mapped_payload)s::jsonb, mapped_payload),
                        stored_record_id = COALESCE(%(stored_record_id)s, stored_record_id),
                        partner_id = COALESCE(%(partner_id)s, partner_id),
                        partner_name = COALESCE(%(partner_name)s, partner_name),
                        retry_count = retry_count + %(retry_count_increment)s,
                        retryable = CASE
                            WHEN %(clear_retry_state)s THEN FALSE
                            WHEN %(retryable)s::boolean IS NULL THEN retryable
                            ELSE %(retryable)s::boolean
                        END,
                        last_retry_at = CASE
                            WHEN %(retry_count_increment)s > 0 THEN NOW()
                            WHEN %(clear_retry_state)s THEN NULL
                            ELSE last_retry_at
                        END,
                        next_retry_at = CASE
                            WHEN %(clear_retry_state)s THEN NULL
                            WHEN %(next_retry_at)s::timestamptz IS NULL THEN next_retry_at
                            ELSE %(next_retry_at)s::timestamptz
                        END,
                        updated_at = NOW(),
                        processed_at = NOW()
                    WHERE id = %(id)s
                    """,
                    {
                        "id": intake_id,
                        "status": status,
                        "error": error,
                        "enriched_payload": json.dumps(enriched_payload) if enriched_payload is not None else None,
                        "mapped_payload": json.dumps(mapped_payload) if mapped_payload is not None else None,
                        "stored_record_id": stored_record_id,
                        "partner_id": partner_id,
                        "partner_name": partner_name,
                        "retryable": retryable,
                        "retry_count_increment": 1 if increment_retry_count else 0,
                        "next_retry_at": next_retry_at,
                        "clear_retry_state": clear_retry_state,
                    },
                )
            connection.commit()

    def cleanup_processed_payloads(self, *, retention_days: int, limit: int) -> dict[str, int]:
        self.ensure_intake_schema()
        self.ensure_image_action_schema()
        self.ensure_schema()
        self.ensure_skipped_update_schema()

        retention_days = max(0, retention_days)
        limit = max(1, limit)
        counts = {
            "intake": 0,
            "records": 0,
            "image_actions": 0,
            "skipped_updates": 0,
        }

        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    WITH eligible AS (
                        SELECT id
                        FROM {self.intake_table}
                        WHERE status IN ('success', 'skipped')
                          AND processed_at IS NOT NULL
                          AND processed_at <= NOW() - (%(retention_days)s * INTERVAL '1 day')
                          AND (
                              raw_record ? 'payload'
                              OR raw_payload ? 'farmer'
                              OR enriched_payload IS NOT NULL
                              OR mapped_payload IS NOT NULL
                          )
                        ORDER BY id
                        LIMIT %(limit)s
                    )
                    UPDATE {self.intake_table} intake
                    SET raw_record = jsonb_build_object(
                            '_cleanup', true,
                            'record_id', intake.record_id,
                            'batch_reference', intake.batch_reference,
                            'cleaned_at', NOW()
                        ),
                        raw_payload = jsonb_build_object(
                            '_cleanup', true,
                            'record_id', intake.record_id,
                            'batch_reference', intake.batch_reference,
                            'cleaned_at', NOW()
                        ),
                        enriched_payload = NULL,
                        mapped_payload = NULL,
                        updated_at = NOW()
                    FROM eligible
                    WHERE intake.id = eligible.id
                    """
                    ,
                    {"retention_days": retention_days, "limit": limit},
                )
                counts["intake"] = cursor.rowcount

                cursor.execute(
                    f"""
                    WITH eligible AS (
                        SELECT action.id
                        FROM {self.image_action_table} action
                        JOIN {self.intake_table} intake ON intake.id = action.intake_id
                        WHERE intake.status IN ('success', 'skipped')
                          AND action.status IN ('success', 'skipped', 'failed')
                          AND intake.processed_at IS NOT NULL
                          AND intake.processed_at <= NOW() - (%(retention_days)s * INTERVAL '1 day')
                          AND NOT (action.image_payload ? '_cleanup')
                        ORDER BY action.id
                        LIMIT %(limit)s
                    )
                    UPDATE {self.image_action_table} action
                    SET image_payload = jsonb_build_object(
                            '_cleanup', true,
                            'record_id', action.record_id,
                            'image_label', action.image_label,
                            'filename', action.filename,
                            'content_type', action.content_type,
                            'storage_file_id', action.storage_file_id,
                            'cleaned_at', NOW()
                        ),
                        updated_at = NOW()
                    FROM eligible
                    WHERE action.id = eligible.id
                    """
                    ,
                    {"retention_days": retention_days, "limit": limit},
                )
                counts["image_actions"] = cursor.rowcount

                cursor.execute(
                    f"""
                    WITH eligible AS (
                        SELECT id
                        FROM {self.table}
                        WHERE status = 'stored'
                          AND updated_at <= NOW() - (%(retention_days)s * INTERVAL '1 day')
                          AND (raw_payload ? 'farmer' OR mapped_payload ? 'given_name')
                        ORDER BY id
                        LIMIT %(limit)s
                    )
                    UPDATE {self.table} records
                    SET raw_payload = jsonb_build_object(
                            '_cleanup', true,
                            'record_id', records.record_id,
                            'batch_reference', records.batch_reference,
                            'cleaned_at', NOW()
                        ),
                        mapped_payload = jsonb_build_object(
                            '_cleanup', true,
                            'record_id', records.record_id,
                            'batch_reference', records.batch_reference,
                            'cleaned_at', NOW()
                        ),
                        updated_at = NOW()
                    FROM eligible
                    WHERE records.id = eligible.id
                    """
                    ,
                    {"retention_days": retention_days, "limit": limit},
                )
                counts["records"] = cursor.rowcount

                cursor.execute(
                    f"""
                    WITH eligible AS (
                        SELECT id
                        FROM {self.skipped_update_table}
                        WHERE created_at <= NOW() - (%(retention_days)s * INTERVAL '1 day')
                          AND (raw_payload ? 'farmer' OR mapped_payload ? 'given_name')
                        ORDER BY id
                        LIMIT %(limit)s
                    )
                    UPDATE {self.skipped_update_table} skipped
                    SET raw_payload = jsonb_build_object(
                            '_cleanup', true,
                            'record_id', skipped.record_id,
                            'batch_reference', skipped.batch_reference,
                            'cleaned_at', NOW()
                        ),
                        mapped_payload = jsonb_build_object(
                            '_cleanup', true,
                            'record_id', skipped.record_id,
                            'batch_reference', skipped.batch_reference,
                            'cleaned_at', NOW()
                        )
                    FROM eligible
                    WHERE skipped.id = eligible.id
                    """
                    ,
                    {"retention_days": retention_days, "limit": limit},
                )
                counts["skipped_updates"] = cursor.rowcount
            connection.commit()

        return counts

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


def _row_value(row: Any, index: int) -> Any:
    return row[index] if len(row) > index else None
