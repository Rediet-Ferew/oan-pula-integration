"""The code lists of the registry's Master Data: the only codes a record may carry.

The registry refuses a coded value that is not on its Master Data list, and registries write
the same value differently: "CROP_MAIZE" in one is "maize" in another. The mapping works in
the codes of the shipped tables; here each becomes the one this registry's list holds.
"""
import re
from collections.abc import Callable, Mapping
from typing import Any

# Where a coded value goes, and the Master Data list it must be on.
FIELDS: dict[str, dict[str, str]] = {
    "farmer_personal_details": {
        "gender": "GENDER", "marital_status": "MARITAL_STATUS", "education_level": "EDUCATION_LEVEL",
        "language_spoken": "LANGUAGE", "local_language": "LANGUAGE", "farming_type": "FARMING_TYPE"},
    "farmer_phones": {"phone_type": "PHONE_NUMBER_TYPE"},
    "farmer_socio_economic_health": {"income_sources": "SOURCE_OF_INCOME",
                                     "source_of_income": "SOURCE_OF_INCOME"},
    "hh_members": {"gender": "GENDER", "relationship_to_the_head": "RELATIONSHIP_TO_HEAD"},
    "farmer_lands": {"land_ownership_type": "LAND_OWNERSHIP_TYPE", "unit": "LAND_SIZE_UNIT"},
    "farmer_crops_intake": {"commodity": "CROP_COMMODITY", "end_use": "CROP_END_USE"},
    "farmer_livestock_intake": {"livestock_type": "LIVESTOCK_TYPE"},
    "farmer_farm_inputs_intake": {
        "machinery_types": "FARM_MACHINERY", "machinery_type": "FARM_MACHINERY",
        "finance_access_types": "FINANCE_ACCESS_TYPE", "finance_access_type": "FINANCE_ACCESS_TYPE",
        "water_sources": "WATER_SOURCE", "water_source": "WATER_SOURCE",
        "livestock_water_sources": "WATER_SOURCE", "livestock_water_source": "WATER_SOURCE"},
    "farmer_membership": {"primary_commodity": "CROP_COMMODITY",
                          "farmer_cluster_role": "FARMER_CLUSTER_ROLE"},
}
LISTS = tuple(sorted({name for fields in FIELDS.values() for name in fields.values()}))

# What a code of the shipped tables is called in a registry on the Gen1 codes, where more than
# the letter case differs (farmer-registry register_domain/codelists.py).
RENAMED: dict[str, dict[str, str]] = {
    "CROP_COMMODITY": {
        **{f"CROP_{name.upper()}": name for name in (
            "malt_barley", "enset", "teff", "maize", "sesame", "tomato", "onion", "avocado",
            "banana", "mango", "soybean")},
        "CROP_NOUG": "nug", "CROP_KORARIMA": "korerima"},
    "FARMING_TYPE": {"CROP": "crop_farming", "LIVESTOCK": "livestock_farming", "MIXED": "mixed_farming"},
    "FARM_MACHINERY": {"MACH_TRACTOR": "tractor", "MACH_COMBINE": "combine_harvester",
                       "MACH_ROW_PLANTER": "planter", "MACH_THRESHER": "multi_crop_trasher"},
    "EDUCATION_LEVEL": {"CAN_READ_AND_WRITE": "read_write"},
    "LANGUAGE": {"AFAAN_OROMO": "Afaan Oromoo", "SIDAAMU_AFOO": "Sidamo", "GURAGIGNA": "Gurage",
                 "HADIYYISA": "Hadiyya", "KAFI_NOONOO": "Kafa"},
    "LIVESTOCK_TYPE": {f"LSTK_{name.upper()}": name for name in (
        "cattle", "camel", "sheep", "goat", "chicken", "donkey", "horse", "mule")},
    "RELATIONSHIP_TO_HEAD": {"OTHER_RELATIVE": "Other"},
    "SOURCE_OF_INCOME": {"SOI_CROP_PRODUCTION": "crop", "SOI_LIVESTOCK_PRODUCTION": "livestock",
                         "SOI_GOVERNMENT_NGO_SUPPORT": "gov_ngo", "SOI_OTHERS": "other"},
    "WATER_SOURCE": {
        "WS_RAINFED": "rainfall", "WS_IRRIGATION_GROUND": "irrigation_ground",
        "WS_IRRIGATION_SURFACE": "irrigation_surface", "WS_WELL_GROUND": "well_water",
        "WS_WATER_HARVESTING": "water_harvesting", "WS_SURFACE_WATER": "surface_water"},
}
# Gen1 has no plain spouse or child: which it is follows from the member's gender.
BY_GENDER = {"SPOUSE": {"male": "Husband - Head", "female": "Wife - Head"},
             "CHILD": {"male": "Son", "female": "Daughter"}}


def comparable(value: object) -> str:
    """Letter case, spaces and punctuation do not make a different code."""
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")


class CodeLists:
    """The lists as read. One that is missing or empty is not judged, as in the registry."""

    def __init__(self, lists: Mapping[str, list[str]]) -> None:
        self._exact = {name: frozenset(codes) for name, codes in lists.items() if codes}
        self._alike: dict[str, dict[str, str]] = {}
        for name, codes in lists.items():
            for code in codes:
                self._alike.setdefault(name, {}).setdefault(comparable(code), code)

    def __len__(self) -> int:
        return len(self._exact)

    def knows(self, name: str) -> bool:
        return name in self._exact

    def find(self, name: str, value: object) -> str | None:
        """The list's own code for this value, however it is written."""
        if isinstance(value, str) and value in self._exact.get(name, ()):
            return value
        return self._alike.get(name, {}).get(comparable(value))

    def resolve(self, name: str, value: str, gender: object = None) -> str | None:
        """The list's code for a code of the shipped tables. None when it holds none."""
        if not self.knows(name):
            return value
        candidates = [value, RENAMED.get(name, {}).get(value)]
        if name == "RELATIONSHIP_TO_HEAD":
            candidates.append(BY_GENDER.get(value, {}).get(comparable(gender)))
        return next((found for candidate in candidates if candidate
                     and (found := self.find(name, candidate))), None)


def fetch_lists(call: Callable[[str, dict[str, Any]], Any]) -> CodeLists:
    lists: dict[str, list[str]] = {}
    for name in LISTS:
        answer = call("/attributes/get_attribute_values", {"attribute_id": name})
        rows = answer.get("attribute_values") if isinstance(answer, dict) else answer
        lists[name] = [str(row["value_code"]) for row in rows or []]
    return CodeLists(lists)
