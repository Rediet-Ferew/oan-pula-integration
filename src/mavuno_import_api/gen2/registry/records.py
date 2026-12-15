"""Rows as the registry takes them."""
from typing import Any

HOUSEHOLD_REGISTER = "9055ab43-c85d-4833-bd00-ca657bb72644"


def resolved(row: dict[str, Any], files: dict[str, Any]) -> dict[str, Any]:
    """A row ready to send: what stands for each file in its place, nothing internal left in it."""
    out = {}
    for key, value in row.items():
        if key.startswith("__"):
            continue
        if isinstance(value, dict) and "__media_ref" in value:
            value = files[value["__media_ref"]]
        out[key] = value
    return out
