from datetime import date

import pytest

from mavuno_import_api.gen2.normalise.text import (
    ec_to_gregorian,
    gregorian_to_ec,
    is_ethiopic,
    is_valid_name,
    national_phone,
    parse_date,
    parse_ec_date,
    to_bool,
    token,
)


@pytest.mark.parametrize(("value", "expected"), [
    ("251911000111", "911000111"), ("+251711000111", "711000111"), ("0911000111", "911000111"),
    ("+251 911 000 111", "911000111"), ("251811000111", None), ("12345", None), (None, None),
])
def test_phone(value, expected):
    assert national_phone(value) == expected


@pytest.mark.parametrize(("ec", "gregorian"), [
    ((2016, 1, 1), date(2023, 9, 12)),   # Ethiopian new year after a leap year
    ((2015, 13, 6), date(2023, 9, 11)),  # Pagume 6 exists only before a leap year
    ((2017, 4, 23), date(2025, 1, 1)),
    ((2016, 13, 5), date(2024, 9, 10)),
])
def test_ec_conversion(ec, gregorian):
    assert ec_to_gregorian(*ec) == gregorian


def test_gregorian_to_ec_round_trips_every_day():
    assert gregorian_to_ec(date(2023, 9, 12)) == "2016-01-01"
    assert gregorian_to_ec(date(2023, 9, 11)) == "2015-13-06"
    for ordinal in range(date(1900, 1, 1).toordinal(), date(2037, 1, 1).toordinal()):
        day = date.fromordinal(ordinal)
        assert ec_to_gregorian(*map(int, gregorian_to_ec(day).split("-"))) == day


def test_ec_rejects_impossible_dates():
    assert parse_ec_date("2016-13-6") is None
    assert parse_ec_date("2016-14-1") is None
    assert parse_ec_date("nonsense") is None


def test_dates_and_bools_and_tokens():
    assert parse_date("2026-08-13T16:31:21Z") == date(2026, 8, 13)
    assert parse_date("13/08/2026") is None
    assert (to_bool("Yes"), to_bool("no"), to_bool(True), to_bool("maybe")) == (True, False, True, None)
    assert token("Mixed Farming") == "mixed_farming"


def test_names():
    assert is_valid_name("O'Neil-Kassa")
    assert is_valid_name("O\u2019Neil")
    assert not is_valid_name("Abebe.")
    assert not is_valid_name("x" * 101)
    assert is_valid_name("አበበ")
    assert not is_valid_name("Abebe1")
    assert is_ethiopic("አበበ ካሳ")
    assert not is_ethiopic("Abebe")
