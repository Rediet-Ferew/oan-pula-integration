"""Report failed Mavuno farmer imports and their matching Odoo profiles."""
from __future__ import annotations

import argparse
import csv
import json
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any, TypeVar

from .config import get_settings


logger = logging.getLogger(__name__)
_Value = TypeVar("_Value")


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def mavuno_farm_id(raw_record: Any, raw_payload: Any) -> str | None:
    """Extract a Mavuno farm ID from either supported intake payload shape."""
    record = _as_dict(raw_record)
    payload = _as_dict(raw_payload)
    nested_payload = _as_dict(record.get("payload"))

    for candidate in (record, payload, nested_payload):
        # Land-information requests store farm_id at the top level; farmer
        # submissions store it under source metadata.
        farm_id = candidate.get("farm_id")
        if farm_id not in (None, ""):
            return str(farm_id).strip() or None
        for key in ("source_metadata", "mavuno_source_metadata"):
            metadata = _as_dict(candidate.get(key))
            farm_id = metadata.get("farm_id")
            if farm_id not in (None, ""):
                return str(farm_id).strip() or None
    return None


def _chunks(values: list[_Value], size: int) -> Iterable[list[_Value]]:
    for index in range(0, len(values), size):
        yield values[index : index + size]


def _required_url(value: str | None, name: str) -> str:
    if value:
        return value
    raise SystemExit(f"{name} must be set, either as an argument or environment variable.")


def _latest_failed_rows(connection, *, batch_size: int) -> list[dict[str, Any]]:
    """Stream one representative row for each failed record ID.

    The report needs an ID match, rather than the latest error chronology, so it
    deliberately avoids an expensive database sort over the full intake history.
    """
    with connection.cursor(name="failed_intake_rows") as cursor:
        cursor.itersize = batch_size
        cursor.execute(
            """
            SELECT id, record_id, batch_reference, error, retry_count, created_at, updated_at
            FROM mavuno_import_intake
            WHERE write_target = 'odoo_direct'
              AND status = 'failed'
            """
        )
        latest_ids: list[int] = []
        seen_record_ids: set[str] = set()
        scanned = 0
        while batch := cursor.fetchmany(batch_size):
            for intake_id, record_id, *_ in batch:
                scanned += 1
                # Keep separate rows with no record ID rather than collapsing them together.
                key = record_id if record_id is not None else f"intake:{intake_id}"
                if key not in seen_record_ids:
                    seen_record_ids.add(key)
                    latest_ids.append(intake_id)
            logger.info(
                "Intake scan: scanned=%s unique_failed_records=%s",
                scanned,
                len(latest_ids),
            )

    rows: list[dict[str, Any]] = []
    for batch_number, intake_ids in enumerate(_chunks(latest_ids, batch_size), start=1):
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, record_id, batch_reference, error, retry_count,
                       created_at, updated_at, raw_record, raw_payload
                FROM mavuno_import_intake
                WHERE id = ANY(%s)
                """,
                (intake_ids,),
            )
            for row in cursor.fetchall():
                (
                    intake_id, record_id, batch_reference, error, retry_count,
                    created_at, updated_at, raw_record, raw_payload,
                ) = row
                rows.append(
                    {
                        "intake_id": intake_id,
                        "record_id": record_id,
                        "batch_reference": batch_reference,
                        "error": error,
                        "retry_count": retry_count,
                        "created_at": created_at,
                        "updated_at": updated_at,
                        "mavuno_farm_id": mavuno_farm_id(raw_record, raw_payload),
                    }
                )
        logger.info(
            "Payload read: batch=%s records_loaded=%s/%s",
            batch_number,
            len(rows),
            len(latest_ids),
        )
    return rows


def _profile_matches(
    connection, farm_ids: set[str], *, batch_size: int
) -> dict[str, list[tuple[int, str | None]]]:
    if not farm_ids:
        return {}
    matches: dict[str, list[tuple[int, str | None]]] = {}
    ordered_farm_ids = sorted(farm_ids)
    for batch_number, ids in enumerate(_chunks(ordered_farm_ids, batch_size), start=1):
        with connection.cursor() as cursor:
            cursor.execute(
                """
                WITH wanted(mavuno_farm_id) AS (
                    SELECT UNNEST(%s::text[])
                )
                SELECT wanted.mavuno_farm_id, rp.id, rp.name
                FROM wanted
                JOIN g2p_id_type typ
                  ON typ.name = 'Mavuno Farmer ID'
                JOIN g2p_reg_id gid
                  ON gid.id_type = typ.id
                 AND gid.value = wanted.mavuno_farm_id
                JOIN res_partner rp
                  ON rp.id = gid.partner_id
                 AND rp.is_farmer = 'yes'
                ORDER BY wanted.mavuno_farm_id, rp.id
                """,
                (ids,),
            )
            for farm_id, partner_id, partner_name in cursor.fetchall():
                matches.setdefault(farm_id, []).append((partner_id, partner_name))
        logger.info(
            "Farmer-profile lookup: batch=%s farm_ids_checked=%s/%s matches=%s",
            batch_number,
            min(batch_number * batch_size, len(ordered_farm_ids)),
            len(ordered_farm_ids),
            sum(len(value) for value in matches.values()),
        )
    return matches


def build_report(intake_url: str, odoo_url: str, output: Path, *, batch_size: int) -> dict[str, int]:
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover - deployment guard
        raise SystemExit("psycopg is required. Install the service dependencies first.") from exc

    logger.info("Connecting to intake database and scanning failed odoo_direct records.")
    with psycopg.connect(intake_url) as intake_connection:
        rows = _latest_failed_rows(intake_connection, batch_size=batch_size)
    farm_ids = {row["mavuno_farm_id"] for row in rows if row["mavuno_farm_id"]}
    logger.info("Extracted %s distinct Mavuno farm IDs from %s failed records.", len(farm_ids), len(rows))
    logger.info("Connecting to Odoo database for batched farmer-profile matching.")
    with psycopg.connect(odoo_url) as odoo_connection:
        matches = _profile_matches(odoo_connection, farm_ids, batch_size=batch_size)

    logger.info("Writing CSV report to %s", output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=(
                "intake_id", "record_id", "batch_reference", "mavuno_farm_id", "error",
                "retry_count", "received_at_utc", "updated_at_utc", "profile_match_count",
                "matched_partner_ids", "matched_partner_names", "profile_found",
            ),
        )
        writer.writeheader()
        for row in sorted(rows, key=lambda item: item["intake_id"]):
            profile_matches = matches.get(row["mavuno_farm_id"], [])
            writer.writerow(
                {
                    "intake_id": row["intake_id"],
                    "record_id": row["record_id"],
                    "batch_reference": row["batch_reference"],
                    "mavuno_farm_id": row["mavuno_farm_id"],
                    "error": row["error"],
                    "retry_count": row["retry_count"],
                    "received_at_utc": row["created_at"].isoformat(),
                    "updated_at_utc": row["updated_at"].isoformat(),
                    "profile_match_count": len(profile_matches),
                    "matched_partner_ids": ";".join(str(item[0]) for item in profile_matches),
                    "matched_partner_names": ";".join(item[1] or "" for item in profile_matches),
                    "profile_found": bool(profile_matches),
                }
            )

    return {
        "unique_failed_records": len(rows),
        "records_with_mavuno_farm_id": sum(bool(row["mavuno_farm_id"]) for row in rows),
        "records_found_in_farmer_profile": sum(bool(matches.get(row["mavuno_farm_id"])) for row in rows),
        "records_with_duplicate_profile_matches": sum(
            len(matches.get(row["mavuno_farm_id"], [])) > 1 for row in rows
        ),
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = get_settings()
    parser = argparse.ArgumentParser(
        description="Create a CSV report matching unique failed Mavuno imports to farmer profiles."
    )
    parser.add_argument(
        "--intake-database-url",
        default=settings.database_url,
        help="Defaults to DATABASE_URL or the individual DATABASE_* settings.",
    )
    parser.add_argument(
        "--odoo-database-url",
        default=settings.odoo_database_url,
        help="Defaults to ODOO_DATABASE_URL or ODOO_DATABASE_*; otherwise DATABASE_URL.",
    )
    parser.add_argument("--output", default="failed_odoo_direct_profile_report.csv")
    parser.add_argument(
        "--batch-size",
        type=int,
        default=500,
        help="Rows and Mavuno IDs to process per batch; default: 500.",
    )
    args = parser.parse_args()
    if args.batch_size < 1:
        raise SystemExit("--batch-size must be at least 1.")

    counts = build_report(
        _required_url(args.intake_database_url, "DATABASE_URL"),
        _required_url(args.odoo_database_url, "ODOO_DATABASE_URL or DATABASE_URL"),
        Path(args.output),
        batch_size=args.batch_size,
    )
    print(f"Report written to {args.output}")
    for label, count in counts.items():
        print(f"{label}: {count}")


if __name__ == "__main__":
    main()
