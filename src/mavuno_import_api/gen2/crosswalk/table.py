"""Pula codes to MDS value codes, and Pula locations to MDS geo ids.

Lookups fail closed: an unknown code returns None and the record is reported,
never guessed. The tables are data, so a mapping change needs no release.
"""
from dataclasses import dataclass, field

from ..normalise.text import clean, token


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


def geo_code(value: object) -> str:
    """Kebele codes appear with and without a leading zero."""
    return (clean(value) or "").upper().removeprefix("ET").lstrip("0")


def _name_key(*parts: object) -> tuple[str, ...]:
    return tuple((clean(part) or "").casefold() for part in parts)


@dataclass
class Crosswalk:
    codes: dict[tuple[str, str], str] = field(default_factory=dict)
    geo_by_code: dict[str, GeoRow] = field(default_factory=dict)
    geo_by_name: dict[tuple[str, ...], list[GeoRow]] = field(default_factory=dict)

    def add_code(self, attribute_id: str, pula_code: str, mds_value_code: str) -> None:
        self.codes[(attribute_id, token(pula_code) or "")] = mds_value_code

    def add_geo(self, row: GeoRow) -> None:
        self.geo_by_code[geo_code(row.kebele_code)] = row
        self.geo_by_name.setdefault(_name_key(row.woreda_name, row.kebele_name), []).append(row)

    def code(self, attribute_id: str, pula_code: object) -> str | None:
        return self.codes.get((attribute_id, token(pula_code) or ""))

    def kebele(self, *, kebele_code: object = None, woreda_code: object = None, woreda: object = None,
               kebele: object = None) -> GeoRow | None:
        """By code first, under the woreda it was sent with.

        Then by woreda and kebele name: region and zone spellings differ between
        Pula and the catalogue (Oromia/Oromiya). A pair that is not unique is refused.
        """
        for candidate in (kebele_code, kebele):
            row = self.geo_by_code.get(geo_code(candidate)) if candidate else None
            if row is not None:
                accepted = {geo_code(code) for code in row.accepted_woreda_codes.split("|")}
                if woreda_code and geo_code(woreda_code) not in accepted:
                    return None
                return row
        rows = self.geo_by_name.get(_name_key(woreda, kebele), [])
        return rows[0] if len(rows) == 1 else None
