"""Getting the route ready to run, at start."""
from .config import get_settings, missing_settings
from .crosswalk.loader import ensure_loaded
from .db import ensure_schema


def ensure_ready() -> None:
    """The settings, the ledger's tables and the code tables. Safe to run every time."""
    if missing := missing_settings(get_settings()):
        raise RuntimeError(f"MAVUNO_IMPORT_WRITE_TARGET=gen2_intake needs: {', '.join(missing)}")
    ensure_schema()
    ensure_loaded()
