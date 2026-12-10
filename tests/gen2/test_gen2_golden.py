"""Pula JSON to OAN sections, as a file a reviewer can read beside the mapping sheet.

After an intended mapping change: UPDATE_GOLDEN=1 pytest tests/unit/test_golden.py
"""
import json
import os
from datetime import date
from pathlib import Path

from gen2_records import record
from test_gen2_mapping import crosswalk  # noqa: F401

from mavuno_import_api.gen2.config import Settings
from mavuno_import_api.gen2.contract.models import FarmerRecord
from mavuno_import_api.gen2.mapping.farmer import map_record

GOLDEN = Path(__file__).parent / "fixtures/golden_household.json"


def test_household_matches_the_reviewed_output(crosswalk):  # noqa: F811
    result = map_record(FarmerRecord.model_validate(record()), crosswalk, Settings(),
                        date(2026, 11, 4))
    actual = [{"pula_id": farmer.pula_id, "role": farmer.role, "payload": farmer.payload}
              for farmer in result.farmers]
    if os.environ.get("UPDATE_GOLDEN"):
        GOLDEN.write_text(json.dumps(actual, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    assert actual == json.loads(GOLDEN.read_text(encoding="utf-8"))
