"""Classify land-intake records against the failed farmer-profile CSV reports."""
from __future__ import annotations

import argparse
import csv
import json
import logging
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .config import get_settings
from .failed_profile_report import mavuno_farm_id


logger = logging.getLogger(__name__)


def _required_url(value: str | None, name: str) -> str:
    if value:
        return value
    raise SystemExit(f"{name} must be set, either as an argument or environment variable.")


def _farm_ids_from_csv(path: Path) -> set[str]:
    if not path.is_file():
        raise SystemExit(f"CSV report not found: {path}")
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "mavuno_farm_id" not in reader.fieldnames:
            raise SystemExit(f"CSV report must contain a mavuno_farm_id column: {path}")
        return {
            farm_id
            for row in reader
            if (farm_id := str(row.get("mavuno_farm_id") or "").strip())
        }


def _json_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _land_rows(connection, *, status: str | None, batch_size: int) -> Iterable[dict[str, Any]]:
    query = """
        SELECT id, record_id, batch_reference, status, error, retry_count,
               created_at, updated_at, processed_at, raw_record, raw_payload,
               enriched_payload, mapped_payload
        FROM mavuno_import_intake
        WHERE write_target = 'odoo_direct_land_information'
    """
    parameters: tuple[str, ...] = ()
    if status:
        query += " AND status = %s"
        parameters = (status,)
    query += " AND id > %s ORDER BY id LIMIT %s"

    last_intake_id = 0
    batch_number = 0
    scanned = 0
    while True:
        batch_number += 1
        logger.info(
            "Reading land-intake batch=%s after_intake_id=%s batch_size=%s",
            batch_number,
            last_intake_id,
            batch_size,
        )
        with connection.cursor() as cursor:
            cursor.execute(query, parameters + (last_intake_id, batch_size))
            batch = cursor.fetchall()
        if not batch:
            logger.info("Land-intake scan complete: records_read=%s batches=%s", scanned, batch_number - 1)
            return

        scanned += len(batch)
        last_intake_id = batch[-1][0]
        logger.info(
            "Loaded land-intake batch=%s rows=%s total_rows=%s last_intake_id=%s",
            batch_number,
            len(batch),
            scanned,
            last_intake_id,
        )
        for row in batch:
            (
                intake_id, record_id, batch_reference, row_status, error, retry_count,
                created_at, updated_at, processed_at, raw_record, raw_payload,
                enriched_payload, mapped_payload,
            ) = row
            yield {
                "intake_id": intake_id,
                "record_id": record_id,
                "batch_reference": batch_reference,
                "status": row_status,
                "error": error,
                "retry_count": retry_count,
                "created_at": created_at,
                "updated_at": updated_at,
                "processed_at": processed_at,
                "raw_record": raw_record,
                "raw_payload": raw_payload,
                "enriched_payload": enriched_payload,
                "mapped_payload": mapped_payload,
                "mavuno_farm_id": mavuno_farm_id(raw_record, raw_payload),
            }


def _match_category(farm_id: str | None, *, not_found_ids: set[str], report_ids: set[str]) -> str:
    if farm_id in not_found_ids:
        return "failed_odoo_direct_profile_not_found"
    if farm_id in report_ids:
        return "failed_odoo_direct_profile_report"
    return "neither"


def build_report(
    database_url: str,
    not_found_csv: Path,
    profile_report_csv: Path,
    output: Path,
    *,
    status: str | None,
    batch_size: int,
) -> Counter[str]:
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover - deployment guard
        raise SystemExit("psycopg is required. Install the service dependencies first.") from exc

    not_found_ids = _farm_ids_from_csv(not_found_csv)
    report_ids = _farm_ids_from_csv(profile_report_csv)
    logger.info(
        "Loaded %s IDs from %s and %s IDs from %s.",
        len(not_found_ids), not_found_csv, len(report_ids), profile_report_csv,
    )

    output.parent.mkdir(parents=True, exist_ok=True)
    counts: Counter[str] = Counter()
    with psycopg.connect(database_url) as connection, output.open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=(
                "intake_id", "record_id", "batch_reference", "status", "error", "retry_count",
                "received_at_utc", "updated_at_utc", "processed_at_utc", "mavuno_farm_id",
                "farmer_failure_match", "in_profile_not_found_csv", "in_profile_report_csv",
                "raw_record", "raw_payload", "enriched_payload", "mapped_payload",
            ),
        )
        writer.writeheader()
        for row in _land_rows(connection, status=status, batch_size=batch_size):
            farm_id = row["mavuno_farm_id"]
            category = _match_category(farm_id, not_found_ids=not_found_ids, report_ids=report_ids)
            counts[category] += 1
            writer.writerow(
                {
                    "intake_id": row["intake_id"],
                    "record_id": row["record_id"],
                    "batch_reference": row["batch_reference"],
                    "status": row["status"],
                    "error": row["error"],
                    "retry_count": row["retry_count"],
                    "received_at_utc": row["created_at"].isoformat(),
                    "updated_at_utc": row["updated_at"].isoformat(),
                    "processed_at_utc": row["processed_at"].isoformat() if row["processed_at"] else "",
                    "mavuno_farm_id": farm_id,
                    "farmer_failure_match": category,
                    "in_profile_not_found_csv": bool(farm_id in not_found_ids),
                    "in_profile_report_csv": bool(farm_id in report_ids),
                    "raw_record": _json_value(row["raw_record"]),
                    "raw_payload": _json_value(row["raw_payload"]),
                    "enriched_payload": _json_value(row["enriched_payload"]),
                    "mapped_payload": _json_value(row["mapped_payload"]),
                }
            )
    return counts


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = get_settings()
    parser = argparse.ArgumentParser(
        description="Match land-information intake records to failed farmer-profile CSV reports."
    )
    parser.add_argument("--database-url", default=settings.database_url)
    parser.add_argument("--not-found-csv", default="failed_odoo_direct_profile_not_found.csv")
    parser.add_argument("--profile-report-csv", default="failed_odoo_direct_profile_report.csv")
    parser.add_argument("--output", default="odoo_direct_land_information_farmer_failure_matches.csv")
    parser.add_argument(
        "--status",
        help="Optional intake status filter, for example failed. Defaults to every land-information intake record.",
    )
    parser.add_argument("--batch-size", type=int, default=500)
    args = parser.parse_args()
    if args.batch_size < 1:
        raise SystemExit("--batch-size must be at least 1.")

    counts = build_report(
        _required_url(args.database_url, "DATABASE_URL"),
        Path(args.not_found_csv),
        Path(args.profile_report_csv),
        Path(args.output),
        status=args.status,
        batch_size=args.batch_size,
    )
    print(f"Report written to {args.output}")
    for category in ("failed_odoo_direct_profile_not_found", "failed_odoo_direct_profile_report", "neither"):
        print(f"{category}: {counts[category]}")


if __name__ == "__main__":
    main()
