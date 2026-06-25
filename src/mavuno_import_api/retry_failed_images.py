from __future__ import annotations

import argparse
import logging
import sys
import time

from .config import get_settings
from .database import ImageActionRecord, MavunoDatabase
from .image_storage import cached_image_available, cleanup_cached_image, payload_with_cached_image
from .import_processor import _format_image_action_error
from .odoo_direct_db import OdooDirectDatabase


logger = logging.getLogger(__name__)


def _parse_statuses(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _has_image_content(action: ImageActionRecord, settings) -> bool:
    payload = action.image_payload if isinstance(action.image_payload, dict) else {}
    return bool(payload.get("content") or payload.get("data_base64") or cached_image_available(settings, payload))


def retry_failed_images(
    *,
    limit: int,
    sleep_seconds: float,
    statuses: list[str],
    record_id: str | None = None,
    partner_id: int | None = None,
    dry_run: bool = False,
    delete_on_success: bool = False,
) -> dict[str, int]:
    settings = get_settings()
    database = MavunoDatabase(settings)
    odoo = OdooDirectDatabase(settings)
    actions = database.list_recoverable_image_actions(
        statuses=statuses,
        limit=limit,
        record_id=record_id,
        partner_id=partner_id,
    )
    counts = {
        "found": len(actions),
        "processed": 0,
        "success": 0,
        "failed": 0,
        "skipped": 0,
        "deleted": 0,
    }

    logger.info(
        "Found %s recoverable image action(s). statuses=%s record_id=%s partner_id=%s dry_run=%s delete_on_success=%s",
        len(actions),
        statuses,
        record_id,
        partner_id,
        dry_run,
        delete_on_success,
    )

    for action in actions:
        if not _has_image_content(action, settings):
            error = (
                "Image recovery skipped; stored image_payload has no content/data_base64 or readable retry cache file. "
                f"action_id={action.id}; partner_id={action.partner_id}; land_id={action.target_key}; "
                f"label={action.image_label}"
            )
            logger.warning(error)
            if not dry_run:
                database.update_image_action(action.id, status="failed", error=error)
            counts["skipped"] += 1
            continue

        logger.info(
            "Retrying image action. action_id=%s partner_id=%s land_id=%s label=%s",
            action.id,
            action.partner_id,
            action.target_key,
            action.image_label,
        )

        if dry_run:
            counts["processed"] += 1
            continue

        try:
            certificate = payload_with_cached_image(settings, action.image_payload)
            result = odoo.attach_land_certificate_image(
                partner_id=action.partner_id,
                land_id=action.target_key,
                certificate=certificate,
            )
            database.update_image_action(
                action.id,
                status="success",
                storage_file_id=result.storage_file_id,
                error=None,
            )
            cleanup_cached_image(settings, action.image_payload)
            if delete_on_success:
                database.delete_image_action(action.id)
                counts["deleted"] += 1
            logger.info(
                "Recovered image action. action_id=%s storage_file_id=%s land_information_id=%s",
                action.id,
                result.storage_file_id,
                result.land_information_id,
            )
            counts["success"] += 1
        except Exception as exc:
            error = _format_image_action_error(action, exc)
            logger.exception(error)
            database.update_image_action(action.id, status="failed", error=error)
            counts["failed"] += 1
        finally:
            counts["processed"] += 1

        if sleep_seconds > 0:
            time.sleep(sleep_seconds)

    logger.info("Image recovery complete. counts=%s", counts)
    return counts


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Retry failed Mavuno land certificate image actions using stored image payloads."
    )
    parser.add_argument("--limit", type=int, default=50, help="Maximum number of image actions to process.")
    parser.add_argument("--sleep", type=float, default=1.0, help="Seconds to sleep between image actions.")
    parser.add_argument(
        "--statuses",
        default="failed",
        help="Comma-separated image action statuses to retry, for example failed,queued.",
    )
    parser.add_argument("--record-id", help="Only retry image actions for this record_id.")
    parser.add_argument("--partner-id", type=int, help="Only retry image actions for this partner_id.")
    parser.add_argument("--dry-run", action="store_true", help="List/process candidates without writing to Odoo.")
    parser.add_argument(
        "--delete-on-success",
        action="store_true",
        help="Delete image action rows after the certificate is attached successfully.",
    )
    parser.add_argument("--log-level", default="INFO", help="Python logging level.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    counts = retry_failed_images(
        limit=args.limit,
        sleep_seconds=args.sleep,
        statuses=_parse_statuses(args.statuses),
        record_id=args.record_id,
        partner_id=args.partner_id,
        dry_run=args.dry_run,
        delete_on_success=args.delete_on_success,
    )
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
