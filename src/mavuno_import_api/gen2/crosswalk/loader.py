"""Load crosswalks: CSV seeds into the ledger, and the ledger into memory."""
import argparse
import csv
import time
from functools import lru_cache
from pathlib import Path

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import CrosswalkCode, CrosswalkGeo, ensure_schema, session_scope
from ..registry.staff_api import StaffApi
from .guard import invalid_codes
from .locations import Locations
from .table import Crosswalk, GeoRow

# Every replica picks up a reload within this time.
CACHE_SECONDS = 300
DATA = Path(__file__).parents[1] / "data"
_cache: Crosswalk | None = None
_loaded_at = 0.0


def load(session: Session) -> Crosswalk:
    table = Crosswalk()
    for code in session.scalars(select(CrosswalkCode).where(CrosswalkCode.active)):
        table.add_code(code.attribute_id, code.pula_code, code.mds_value_code)
    for geo in session.scalars(select(CrosswalkGeo).where(CrosswalkGeo.active)):
        table.add_geo(GeoRow(geo.pula_kebele_code, geo.kebele_name, geo.pula_woreda_code, geo.woreda_name,
                             geo.pula_zone_code, geo.zone_name, geo.pula_region_code, geo.region_name,
                             geo.mds_kebele_id, geo.mds_woreda_id, geo.mds_zone_id, geo.mds_region_id,
                             geo.accepted_woreda_codes))
    return table


@lru_cache
def locations() -> Locations | None:
    """Master Data, when its address is set. It takes the service account's own sign-in."""
    settings = get_settings()
    if not settings.master_data_url:
        return None
    return Locations(StaffApi(settings, httpx.Client(), settings.master_data_url).call)


def in_use(session: Session) -> Crosswalk:
    """The tables, with the location ids and the codes the registry knows."""
    table = load(session)
    master = locations()
    return master.apply(table) if master else table


def cached(session: Session) -> Crosswalk:
    global _cache, _loaded_at
    if _cache is None or time.monotonic() - _loaded_at > CACHE_SECONDS:
        table = in_use(session)
        if bad := invalid_codes(table):
            # Fail closed: nothing else checks these on the way to the register.
            raise ValueError(f"crosswalk holds codes outside the ETH-OAN pack: {bad[:5]}")
        _cache, _loaded_at = table, time.monotonic()
    return _cache


def invalidate() -> None:
    global _cache
    _cache = None
    if master := locations():
        master.refresh()


def _upsert(session: Session, model: type, rows: list[dict[str, object]], keys: list[str]) -> None:
    for start in range(0, len(rows), 1000):
        statement = insert(model).values(rows[start:start + 1000])
        updates = {column: statement.excluded[column] for column in rows[0] if column not in keys}
        session.execute(statement.on_conflict_do_update(index_elements=keys, set_=updates))


def import_codes(session: Session, path: Path) -> int:
    with path.open(encoding="utf-8", newline="") as handle:
        rows: list[dict[str, object]] = [
            {"attribute_id": row["attribute_id"], "pula_code": row["pula_code"],
             "mds_value_code": row["mds_value_code"], "note": row.get("note") or None, "active": True}
            for row in csv.DictReader(handle)]
    if rows:
        _upsert(session, CrosswalkCode, rows, ["attribute_id", "pula_code"])
    return len(rows)


def import_geo(session: Session, path: Path, *, allow_legacy_ids: bool = False) -> int:
    with path.open(encoding="utf-8", newline="") as handle:
        rows: list[dict[str, object]] = [{**row, "active": True} for row in csv.DictReader(handle)]
    if not allow_legacy_ids and any(not str(row["mds_kebele_id"]).startswith("ET") for row in rows):
        raise ValueError("legacy location ids: this file is for the local stack only")
    if rows:
        _upsert(session, CrosswalkGeo, rows, ["pula_kebele_code"])
    return len(rows)


def ensure_loaded() -> None:
    """Load the shipped tables into an empty ledger. Tables already there are left as they are."""
    with session_scope() as session:
        if not session.scalar(select(func.count()).select_from(CrosswalkCode)):
            import_codes(session, DATA / "crosswalk_codes.csv")
        if not session.scalar(select(func.count()).select_from(CrosswalkGeo)):
            import_geo(session, DATA / "crosswalk_geo.csv")


def main() -> None:
    parser = argparse.ArgumentParser(description="Load crosswalk seed files into the ledger")
    parser.add_argument("--codes", type=Path)
    parser.add_argument("--geo", type=Path)
    parser.add_argument("--allow-legacy-geo-ids", action="store_true",
                        help="local stack only: its Master Data still has the legacy catalogue")
    args = parser.parse_args()
    ensure_schema()
    with session_scope() as session:
        if args.codes:
            print(f"codes: {import_codes(session, args.codes)}")
        if args.geo:
            print(f"geo: {import_geo(session, args.geo, allow_legacy_ids=args.allow_legacy_geo_ids)}")
