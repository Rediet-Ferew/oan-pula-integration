"""Pula codes to MDS value codes, and Pula locations to MDS geo ids.

Lookups fail closed: an unknown code returns None and the record is reported,
never guessed. The tables are data, so a mapping change needs no release.
"""
import re
from dataclasses import dataclass, field

from ..normalise.text import clean, token
from .codes import CodeLists

# Crosswalk attribute -> Master Data list, where the names differ
PACK_LISTS = {"RELATIONSHIP": "RELATIONSHIP_TO_HEAD", "FINANCE_ACCESS": "FINANCE_ACCESS_TYPE"}


@dataclass(frozen=True)
class GeoRow:
    kebele_code: str
    kebele_name: str
    woreda_code: str
    woreda_name: str | None
    zone_code: str
    zone_name: str | None
    region_code: str
    region_name: str | None
    mds_kebele_id: str
    mds_woreda_id: str
    mds_zone_id: str
    mds_region_id: str
    accepted_woreda_codes: str  # "|"-joined: Pula's, the catalogue's and the pack's codes differ


_LEVEL = re.compile(r"^(KEBELE|WOREDA|ZONE|REGION)-")


def geo_code(value: object) -> str:
    """A location code however it is written: 40411101001, 040411101001, ET040411101001 and
    kebele-ET040411101001 are one kebele."""
    code = _LEVEL.sub("", (clean(value) or "").upper())
    return code.removeprefix("ET").lstrip("0")


def _name_key(*parts: object) -> tuple[str, ...]:
    return tuple((clean(part) or "").casefold() for part in parts)


@dataclass
class Crosswalk:
    codes: dict[tuple[str, str], str] = field(default_factory=dict)
    geo_by_code: dict[str, GeoRow] = field(default_factory=dict)
    geo_by_id: dict[str, GeoRow] = field(default_factory=dict)  # Master Data's own id, or the pack's
    geo_by_name: dict[tuple[str, ...], list[GeoRow]] = field(default_factory=dict)
    lists: CodeLists = field(default_factory=lambda: CodeLists({}))  # the registry's; empty: not read

    def add_code(self, attribute_id: str, pula_code: str, mds_value_code: str) -> None:
        self.codes[(attribute_id, token(pula_code) or "")] = mds_value_code

    def add_geo(self, row: GeoRow) -> None:
        self.geo_by_code[geo_code(row.kebele_code)] = row
        self.geo_by_id[geo_code(row.mds_kebele_id)] = row
        self.geo_by_name.setdefault(_name_key(row.woreda_name, row.kebele_name), []).append(row)

    def code(self, attribute_id: str, pula_code: object) -> str | None:
        """The registry's own code when Pula sent that, or else the table's."""
        own = self.lists.find(PACK_LISTS.get(attribute_id, attribute_id), pula_code)
        return own or self.codes.get((attribute_id, token(pula_code) or ""))

    def kebele(self, *, kebele_code: object = None, woreda_code: object = None, woreda: object = None,
               kebele: object = None) -> GeoRow | None:
        """By code first, under the woreda it was sent with.

        Then by woreda and kebele name: region and zone spellings differ between
        Pula and the catalogue (Oromia/Oromiya). A pair that is not unique is refused.
        """
        for candidate in (kebele_code, kebele):
            code = geo_code(candidate) if candidate else ""
            row = self.geo_by_code.get(code) or self.geo_by_id.get(code) if code else None
            if row is not None:
                accepted = {geo_code(code) for code in (*row.accepted_woreda_codes.split("|"),
                                                        row.mds_woreda_id)}
                if woreda_code and geo_code(woreda_code) not in accepted:
                    return None
                return row
        rows = self.geo_by_name.get(_name_key(woreda, kebele), [])
        return rows[0] if len(rows) == 1 else None
