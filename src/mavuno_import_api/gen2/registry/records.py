"""Ids and rows as the registry takes them."""
import uuid
from typing import Any

# Stable: the same message always gives the same ids.
RECORD_NAMESPACE = uuid.UUID("6f1c2d0e-6a55-4c8e-9a53-7a3f1f7f7e10")

HOUSEHOLD_REGISTER = "9055ab43-c85d-4833-bd00-ca657bb72644"
CROP_REGISTER = "5fa096f8-ffdc-4b0a-ab16-9ca386c23310"


def record_id(message_id: str, *parts: object) -> str:
    return str(uuid.uuid5(RECORD_NAMESPACE, ":".join([message_id, *map(str, parts)])))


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
