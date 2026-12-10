"""Every coded value this service writes, checked against the ETH-OAN pack.

The registry checks some coded values when a section is saved. This covers every list,
and finds a bad mapping before a record is sent rather than record by record.
"""
import json
from functools import lru_cache
from pathlib import Path

from .table import Crosswalk

CODES_FILE = Path(__file__).parents[1] / "data/eth_oan_codes.json"
# Crosswalk attribute -> pack list, where the names differ
PACK_LISTS = {"RELATIONSHIP": "RELATIONSHIP_TO_HEAD", "FINANCE_ACCESS": "FINANCE_ACCESS_TYPE"}


@lru_cache
def pack_lists() -> dict[str, frozenset[str]]:
    lists = json.loads(CODES_FILE.read_text(encoding="utf-8"))["lists"]
    return {name: frozenset(codes) for name, codes in lists.items()}


def invalid_codes(crosswalk: Crosswalk) -> list[str]:
    """"ATTRIBUTE:pula_code -> code" for every mapping the pack does not hold."""
    lists = pack_lists()
    return [f"{attribute}:{pula_code} -> {code}" for (attribute, pula_code), code in crosswalk.codes.items()
            if code not in lists.get(PACK_LISTS.get(attribute, attribute), frozenset())]
