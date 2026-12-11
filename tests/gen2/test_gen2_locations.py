"""Location ids come from the registry's Master Data, whichever way it writes them."""
import csv

import pytest
from gen2_records import single

from mavuno_import_api.gen2.crosswalk import loader
from mavuno_import_api.gen2.crosswalk.guard import pack_lists
from mavuno_import_api.gen2.crosswalk.loader import DATA
from mavuno_import_api.gen2.crosswalk.locations import Locations, LocationsUnavailable
from mavuno_import_api.gen2.crosswalk.table import Crosswalk, GeoRow

MENENA = GeoRow("70203888013", "Menena", "ET080219", "Mirab Abaya", "ET0802", "Gamo", "ET08",
                "South Ethiopian", "ET08021918", "ET080219", "ET0802", "ET08", "ET080219")
PREFIXED = {"kebele": ("kebele-ET070203888013", "woreda-ET080219"),
            "woreda": ("woreda-ET080219", "zone-ET0802"), "zone": ("zone-ET0802", "region-ET08"),
            "region": ("region-ET08", None)}
PACK = {"kebele": ("ET08021918", "ET080219"), "woreda": ("ET080219", "ET0802"),
        "zone": ("ET0802", "ET08"), "region": ("ET08", None)}


class Master:
    def __init__(self, values):
        self.values, self.down, self.calls = values, False, 0

    def __call__(self, path, payload):
        self.calls += 1
        if self.down:
            raise RuntimeError("HTTP 503")
        if path == "/attributes/get_attribute_values":
            return {"attribute_values": [{"value_code": code} for code in pack_lists()[payload["attribute_id"]]]}
        if path == "/geo/get_all_geo_levels":
            return [{"level_id": f"L-{name}", "level_mnemonic": name.upper()} for name in self.values]
        value, parent = self.values[payload["level_id"].removeprefix("L-")]
        return [{"level_value_id": value, "parent_level_value_id": parent}]


def table(*rows):
    found = Crosswalk()
    for row in rows or (MENENA,):
        found.add_geo(row)
    return found


@pytest.mark.parametrize("values", [PREFIXED, PACK])
def test_ids_are_the_registrys_own(values):
    row = Locations(Master(values)).apply(table()).kebele(kebele_code="70203888013")
    assert (row.mds_kebele_id, row.mds_woreda_id, row.mds_zone_id, row.mds_region_id) == tuple(
        values[level][0] for level in ("kebele", "woreda", "zone", "region"))


@pytest.mark.parametrize("values", [PREFIXED, PACK])
@pytest.mark.parametrize("kebele", ["70203888013", "070203888013", 70203888013, "ET070203888013",
                                    "kebele-ET070203888013"])
@pytest.mark.parametrize("woreda", ["ET080219", "080219", "80219", "woreda-ET080219", None])
def test_a_code_may_be_written_any_way(values, kebele, woreda):
    found = Locations(Master(values)).apply(table()).kebele(kebele_code=kebele, woreda_code=woreda)
    assert found and found.kebele_name == "Menena"


def test_a_wrong_code_is_never_guessed():
    found = Locations(Master(PREFIXED)).apply(table())
    assert found.kebele(kebele_code="010101001") is None
    assert found.kebele(kebele_code="70203888013", woreda_code="010101") is None


def test_a_kebele_the_registry_lacks_is_not_sent():
    other = GeoRow("40411101001", "Wirtu Yadi", "ET040411", "Omo Nada", "ET0404", "Jimma", "ET04", "Oromia",
                   "ET04041101", "ET040411", "ET0404", "ET04", "ET040411")
    found = Locations(Master(PREFIXED)).apply(table(MENENA, other))
    assert found.kebele(kebele_code="40411101001") is None and found.kebele(kebele_code="70203888013")


def test_an_outage_keeps_what_was_read():
    master = Master(PREFIXED)
    locations = Locations(master)
    locations.apply(table())
    master.down = True
    locations.refresh()
    assert locations.apply(table()).geo_by_code


def test_with_nothing_read_it_stops():
    master = Master(PREFIXED)
    master.down = True
    with pytest.raises(LocationsUnavailable):
        Locations(master).apply(table())


def test_no_two_shipped_kebeles_share_a_code():
    with (DATA / "crosswalk_geo.csv").open(encoding="utf-8", newline="") as handle:
        rows = [GeoRow(*row.values()) for row in csv.DictReader(handle)]
    found = table(*rows)
    assert len(found.geo_by_code) == len(found.geo_by_id) == len(rows)
    assert not found.geo_by_code.keys() & found.geo_by_id.keys()


def test_the_api_sends_them_and_waits_without_them(api, monkeypatch):
    from sqlalchemy import select

    from mavuno_import_api.gen2.db import Submission, session_scope
    master = Master(PREFIXED)
    locations = Locations(master)
    monkeypatch.setattr(loader, "locations", lambda: locations)
    loader.invalidate()
    try:
        master.down = True
        body = {"records": [{"record_id": "r", "payload": single()}]}
        assert api.post("/mavuno/imports/batch", json=body).status_code == 503
        master.down = False
        assert api.post("/mavuno/imports/batch", json=body).status_code == 200
        with session_scope() as session:
            sent = session.scalars(select(Submission)).one().mapped_payload["sections"]
        assert sent["farmer_location"][0]["geo_lowest_level_value_id"] == "kebele-ET070203888013"
    finally:
        monkeypatch.undo()
        loader.invalidate()
