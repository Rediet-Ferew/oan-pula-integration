"""What the registry's Master Data really holds: its location ids, and its code lists (codes.py).

Registries differ: one calls a kebele "ET04041101", another "kebele-ET040411101001". The
shipped table knows each kebele by Pula's code and by the pack's id, so whichever of the two
Master Data uses is found there, and its woreda, zone and region follow from its parents.
"""
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from .codes import CodeLists, fetch_lists
from .table import Crosswalk, GeoRow, geo_code

_logger = logging.getLogger("mavuno_import_api.gen2.locations")
REFRESH_SECONDS = 3600
LEVELS = ("kebele", "woreda", "zone", "region")
Call = Callable[[str, dict[str, Any]], Any]


class LocationsUnavailable(Exception):
    """Master Data has not answered yet, so no location or code can be trusted."""


@dataclass(frozen=True)
class MasterLocations:
    kebeles: dict[str, str]  # comparable code -> id
    parents: dict[str, str | None]
    lists: CodeLists

    def chain(self, kebele_id: str) -> list[str] | None:
        ids = [kebele_id]
        while len(ids) < len(LEVELS):
            parent = self.parents.get(ids[-1])
            if parent is None:
                return None
            ids.append(parent)
        return ids

    def apply(self, row: GeoRow) -> GeoRow | None:
        """The row with this registry's ids, or None when it does not hold the kebele."""
        for code in (row.mds_kebele_id, row.kebele_code):
            found = self.kebeles.get(geo_code(code))
            ids = self.chain(found) if found else None
            if ids:
                return replace(row, mds_kebele_id=ids[0], mds_woreda_id=ids[1], mds_zone_id=ids[2],
                               mds_region_id=ids[3])
        return None


def fetch(call: Call) -> MasterLocations:
    by_name = {str(level["level_mnemonic"]).strip().lower(): str(level["level_id"])
               for level in call("/geo/get_all_geo_levels", {}) or []}
    if missing := [level for level in LEVELS if level not in by_name]:
        raise LocationsUnavailable(f"Master Data has no level called {', '.join(missing)}")
    parents: dict[str, str | None] = {}
    kebeles: dict[str, str] = {}
    for level in LEVELS:
        for value in call("/geo/get_geo_level_values", {"level_id": by_name[level]}) or []:
            value_id = str(value["level_value_id"])
            parents[value_id] = value.get("parent_level_value_id")
            if level == "kebele":
                kebeles[geo_code(value_id)] = value_id
    if not kebeles:
        raise LocationsUnavailable("Master Data holds no kebeles this account can see")
    lists = fetch_lists(call)
    if not lists:
        raise LocationsUnavailable("Master Data holds no code lists this account can see")
    return MasterLocations(kebeles, parents, lists)


class Locations:
    """Fetched now and then; the last good answer is kept through an outage."""

    def __init__(self, call: Call) -> None:
        self.call = call
        self._lock = threading.Lock()
        self._held: MasterLocations | None = None
        self._due = 0.0

    def current(self) -> MasterLocations:
        with self._lock:
            if self._held is None or time.monotonic() >= self._due:
                try:
                    self._held = fetch(self.call)
                    self._due = time.monotonic() + REFRESH_SECONDS
                except Exception as error:
                    if self._held is None:
                        raise LocationsUnavailable(f"Master Data: {error}"[:300]) from error
                    _logger.warning("Master Data: %s; what was read before is kept", error)
                    self._due = time.monotonic() + 60
            return self._held

    def refresh(self) -> None:
        self._due = 0.0

    def apply(self, table: Crosswalk) -> Crosswalk:
        """The table in this registry's ids, with its code lists. Kebeles it does not hold are left out, so a
        farmer there is reported rather than sent with a location that means nothing."""
        master = self.current()
        result = Crosswalk(codes=table.codes, lists=master.lists)
        for row in table.geo_by_code.values():
            if found := master.apply(row):
                result.add_geo(found)
        if not result.geo_by_code:
            raise LocationsUnavailable("none of Pula's kebeles are in Master Data")
        if left := len(table.geo_by_code) - len(result.geo_by_code):
            _logger.warning("%s of %s kebeles are not in Master Data", left, len(table.geo_by_code))
        return result
