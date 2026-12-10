import csv
import tempfile
import unittest
from pathlib import Path

from mavuno_import_api.match_land_intake_to_farmer_failure_reports import (
    _farm_ids_from_csv,
    _match_category,
)


class LandIntakeFailureMatchTests(unittest.TestCase):
    def test_not_found_report_takes_precedence_when_id_is_in_both_reports(self):
        self.assertEqual(
            _match_category(
                "ET-001",
                not_found_ids={"ET-001"},
                report_ids={"ET-001", "ET-002"},
            ),
            "failed_odoo_direct_profile_not_found",
        )

    def test_profile_report_and_neither_are_classified(self):
        self.assertEqual(
            _match_category("ET-002", not_found_ids=set(), report_ids={"ET-002"}),
            "failed_odoo_direct_profile_report",
        )
        self.assertEqual(
            _match_category(None, not_found_ids=set(), report_ids={"ET-002"}),
            "neither",
        )

    def test_csv_farm_ids_are_trimmed_and_blank_values_are_excluded(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            report = Path(temporary_directory) / "report.csv"
            with report.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=("mavuno_farm_id",))
                writer.writeheader()
                writer.writerows(({"mavuno_farm_id": " ET-001 "}, {"mavuno_farm_id": ""}))

            self.assertEqual(_farm_ids_from_csv(report), {"ET-001"})
