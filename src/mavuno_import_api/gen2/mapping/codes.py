"""Every coded value of a mapped record, checked against the registry's Master Data."""
from typing import Any

from ..crosswalk.codes import FIELDS, CodeLists
from ..errors import Code
from .result import Report

# Left out with a warning when the registry has no such value; any other fails the record.
OPTIONAL = frozenset({"FARM_MACHINERY"})


def use_registry_codes(sections: dict[str, list[dict[str, Any]]], lists: CodeLists, report: Report,
                       path: str) -> None:
    """Put this registry's own codes in, in place."""
    for section, fields in FIELDS.items():
        for row in sections.get(section) or []:
            # Read first: a member's relationship depends on it, and it is replaced below.
            gender = row.get("gender")
            for field, name in fields.items():
                if row.get(field) in (None, "", []):
                    continue
                values = row[field] if isinstance(row[field], list) else [row[field]]
                kept = []
                for value in values:
                    code = lists.resolve(name, value, gender)
                    if code is not None:
                        kept.append(code)
                        continue
                    say = report.warn if name in OPTIONAL else report.error
                    say(Code.CODE_UNMAPPED, f"{path}.{section}.{field}",
                        f"{value!r} is not on the registry's Master Data list {name}"
                        + ("; dropped" if name in OPTIONAL else ""))
                if isinstance(row[field], list):
                    row[field] = list(dict.fromkeys(kept))
                elif kept:
                    row[field] = kept[0]
                else:
                    del row[field]
                if row.get(field) == []:
                    del row[field]
