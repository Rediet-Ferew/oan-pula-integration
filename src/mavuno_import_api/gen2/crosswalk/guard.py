"""The shipped code table, checked against the ETH-OAN pack it is written in.

What a record is sent with is checked against the registry's own Master Data (mapping/codes.py).
This finds a mistake in the table itself.
"""
import json
from functools import lru_cache
from pathlib import Path

from .table import PACK_LISTS, Crosswalk

CODES_FILE = Path(__file__).parents[1] / "data/eth_oan_codes.json"


@lru_cache
def pack_lists() -> dict[str, frozenset[str]]:
    lists = json.loads(CODES_FILE.read_text(encoding="utf-8"))["lists"]
    return {name: frozenset(codes) for name, codes in lists.items()}


def invalid_codes(crosswalk: Crosswalk) -> list[str]:
    """"ATTRIBUTE:pula_code -> code" for every mapping the pack does not hold."""
    lists = pack_lists()
    return [f"{attribute}:{pula_code} -> {code}" for (attribute, pula_code), code in crosswalk.codes.items()
            if code not in lists.get(PACK_LISTS.get(attribute, attribute), frozenset())]
