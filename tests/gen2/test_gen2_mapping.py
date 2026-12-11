import copy
import csv
import json
from datetime import date
from pathlib import Path

import pytest
from gen2_records import URL, record

from mavuno_import_api.gen2.config import Settings
from mavuno_import_api.gen2.contract.models import FarmerRecord
from mavuno_import_api.gen2.crosswalk.loader import DATA
from mavuno_import_api.gen2.crosswalk.guard import invalid_codes
from mavuno_import_api.gen2.crosswalk.table import Crosswalk, GeoRow
from mavuno_import_api.gen2.errors import Code
from mavuno_import_api.gen2.mapping.farmer import map_record

TODAY = date(2026, 11, 4)
KEBELE = GeoRow("70203888013", "Menena", "ET080219", "Mirab Abaya", "ET0802", "Gamo", "ET08",
                "South Ethiopian", "ET08021918", "ET080219", "ET0802", "ET08", "ET080219")


@pytest.fixture
def crosswalk() -> Crosswalk:
    table = Crosswalk()
    path = DATA / "crosswalk_codes.csv"
    with path.open(encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            table.add_code(row["attribute_id"], row["pula_code"], row["mds_value_code"])
    table.add_geo(KEBELE)
    return table


def run(payload, crosswalk, **settings):
    return map_record(FarmerRecord.model_validate(payload), crosswalk, Settings(**settings), TODAY)


def codes(result):
    return {issue.code for issue in result.report.issues}


def test_head_sections(crosswalk):
    result = run(record(), crosswalk)
    assert not result.report.issues
    head, wife = result.farmers
    sections = head.payload["sections"]
    identity = sections["farmer_identity"][0]
    assert identity == {"consent_form": True, "foundational_id": "111122223333", "has_national_id": True, "pula_id": "ET-0001-1",
                        "import_source": "PULA", "enumerator_name": "Test Enumerator",
                        "enumerator_user_id": "enum-7", "data_collection_date": "2026-08-13"}
    assert sections["farmer_personal_details"][0]["middle_name"] == "Kassa"
    assert sections["farmer_personal_details"][0]["language_spoken"] == "AMHARIC"
    assert sections["farmer_personal_details"][0]["birth_date"] == "1990-01-01"
    # The age follows from the birth date (TODAY is 2026-11-04).
    assert sections["farmer_personal_details"][0]["estimated_age"] == 36
    assert sections["farmer_personal_details"][0]["education_level"] == "INTERMEDIARY"
    assert "education_level" not in sections["farmer_socio_economic_health"][0]
    assert sections["farmer_socio_economic_health"][0]["income_sources"] == [
        "SOI_CROP_PRODUCTION", "SOI_LIVESTOCK_PRODUCTION"]
    location = sections["farmer_location"][0]
    assert location["geo_lowest_level_value_id"] == "ET08021918"
    assert (location["longitude"], location["latitude"]) == (37.5, 6.1)
    assert wife.role == "additional_farmer" and wife.head_pula_id == "ET-0001-1"


def test_phones_are_deduped_and_one_is_primary(crosswalk):
    phones = run(record(), crosswalk).farmers[0].payload["sections"]["farmer_phones"]
    assert [phone["phone_number"] for phone in phones] == ["911000111", "922000222"]
    assert [phone["is_primary"] for phone in phones] == [False, True]


def test_children_hang_on_a_land_and_dupes_merge(crosswalk):
    result = run(record(), crosswalk)
    sections = result.farmers[0].payload["sections"]
    assert sections["farmer_lands"][0]["land_ref"] == "land-1"
    certificate = sections["farmer_lands"][0]["certificate_storage_id"]
    assert certificate == {"__media_ref": "certificate-land-1"}
    assert [crop["commodity"] for crop in sections["farmer_crops_intake"]] == ["CROP_BREAD_WHEAT"]
    assert sections["farmer_crops_intake"][0]["link_land_ref"] == "land-1"
    assert sections["farmer_livestock_intake"] == [
        {"link_land_ref": "land-1", "livestock_type": "LSTK_GOAT", "head_count": 5}]
    inputs = sections["farmer_farm_inputs_intake"][0]
    assert inputs["machinery_types"] == ["MACH_TRACTOR"]
    assert any("hovercraft" in warning.message for warning in result.report.warnings)
    assert result.farmers[0].media[0].value == URL


def test_roster_satisfies_oans_tally(crosswalk):
    """validate_household_roster: one head, size = members, male + female = size."""
    sections = run(record(), crosswalk).farmers[0].payload["sections"]
    household, members = sections["household_information"][0], sections["hh_members"]
    assert household["household_head"] == "Abebe Kassa Tesfaye"
    assert household["size_of_group"] == len(members) == 3
    assert (household["number_of_male_members"], household["number_of_female_members"]) == (2, 1)
    assert [member["is_head"] for member in members] == [True, False, False]
    assert "relationship_to_the_head" not in members[0]
    assert [member["relationship_to_the_head"] for member in members[1:]] == ["SPOUSE", "CHILD"]


def test_member_birthdate_is_converted_from_ethiopian(crosswalk):
    members = run(record(), crosswalk).farmers[0].payload["sections"]["hh_members"]
    assert members[2]["birth_date"] == "2018-01-20"


def test_summary_mismatch_is_a_warning_not_an_error(crosswalk):
    payload = record()
    payload["household"]["summary"]["size_of_family"] = 9
    result = run(payload, crosswalk)
    assert result.farmers and any("size_of_family" in w.field for w in result.report.warnings)


def test_additional_farmer_inherits_and_has_no_household_sections(crosswalk):
    wife = run(record(), crosswalk).farmers[1]
    sections = wife.payload["sections"]
    assert wife.pula_id == "ET-0001-1-w"
    assert wife.payload["head_pula_id"] == "ET-0001-1"
    assert sections["farmer_household_lookup"] == [{"is_household_head": False}]
    assert sections["household_information"] == [] and sections["hh_members"] == []
    assert sections["farmer_location"][0]["geo_lowest_level_value_id"] == "ET08021918"
    # No point of her own: the head's, as for the kebele.
    location = sections["farmer_location"][0]
    assert (location["longitude"], location["latitude"]) == (37.5, 6.1)
    assert sections["farmer_identity"][0]["rid"] == "1" * 29
    assert sections["farmer_identity"][0]["has_national_id"] is False
    assert sections["farmer_personal_details"][0]["estimated_age"] == 34
    # Only an age was sent: the birth date is estimated, as pula-import_api did.
    assert sections["farmer_personal_details"][0]["birth_date"] == "1992-09-01"


def test_additional_farmer_without_an_id_is_refused_never_given_one(crosswalk):
    payload = record()
    del payload["additional_farmers"][0]["reference_id"]
    payload["additional_farmers"][0]["membership_reference_id"] = "REF-0001"
    result = run(payload, crosswalk)
    assert Code.ID_INVALID in codes(result) and result.farmers == []


def test_additional_farmers_own_farm_id_comes_first(crosswalk):
    payload = record()
    payload["additional_farmers"][0]["source_metadata"] = {"farm_id": "ET-OWN"}
    assert run(payload, crosswalk).farmers[1].pula_id == "ET-OWN"


@pytest.mark.parametrize(("change", "expected"), [
    (lambda p: p["farmer"]["national_id"].update(value="123"), Code.ID_INVALID),
    (lambda p: p["farmer"]["national_id"].update(type="passport"), Code.ID_INVALID),
    (lambda p: p["farmer"]["location"].update(kebele_code="999"), Code.LOCATION_UNMAPPED),
    (lambda p: p["farmer"]["location"].update(woreda_code="ET010101"), Code.LOCATION_UNMAPPED),
    (lambda p: p["farmer"]["production"]["crop_information"].append({"crop_code": "unobtainium"}),
     Code.CODE_UNMAPPED),
    (lambda p: p["farmer"]["production"]["land_information"][0].update(ownership_type="family_gift"),
     Code.CODE_UNMAPPED),
    (lambda p: p["farmer"]["production"]["land_information"][0].update(total_land_area=None),
     Code.CONTRACT_INVALID),
    (lambda p: p["farmer"]["names"]["amharic"].update(given="Abebe"), Code.CONTRACT_INVALID),
    (lambda p: p["farmer"]["names"]["english"].update(given="Ab3be"), Code.CONTRACT_INVALID),
    (lambda p: p["farmer"]["contact"].update(phones=[{"number": "12", "type": "primary"}]),
     Code.CONTRACT_INVALID),
    (lambda p: p["farmer"]["demographics"].update(birthdate=None, age=12), Code.CONTRACT_INVALID),
    (lambda p: p["farmer"]["demographics"].update(birthdate="2030-01-01"), Code.CONTRACT_INVALID),
    (lambda p: p["additional_farmers"][0].update(national_id={"type": "uid", "value": "111122223333"}),
     Code.ID_DUPLICATE),
    (lambda p: p["additional_farmers"][0].update(reference_id="ET-0001-1"), Code.ID_DUPLICATE),
    (lambda p: p["source_metadata"].update(farm_id="x" * 65), Code.ID_INVALID),
])
def test_each_rule_is_caught_locally(crosswalk, change, expected):
    payload = copy.deepcopy(record())
    change(payload)
    result = run(payload, crosswalk)
    assert expected in codes(result)
    assert result.farmers == []


def test_every_problem_of_a_record_is_reported_at_once(crosswalk):
    payload = record()
    payload["farmer"]["national_id"]["value"] = "1"
    payload["farmer"]["location"]["kebele_code"] = "999"
    assert {Code.ID_INVALID, Code.LOCATION_UNMAPPED} <= codes(run(payload, crosswalk))


def test_real_shape_names_location_language_block_and_fayda_qr(crosswalk):
    """The shape in Pula's live samples, which differs from their own template."""
    payload = record(additional_farmers=[], other_household_members=[])
    farmer = payload["farmer"]
    farmer["location"] = {"region": "South Ethiopian", "zone": "Gamo", "woreda": "Mirab Abaya",
                          "kebele": "Menena", "primary_language_code": "wal", "coordinates": [37.5, 6.1]}
    farmer["names"] = {"english": farmer["names"]["english"],
                       "wolaytta": {"given": "Abeba", "family": "Kasa", "grandfather": "Tesfa"},
                       "other": {"given": None, "family": None, "grandfather": None}}
    farmer["national_id"] = {"type": "fayda_qr", "value": "2" * 29}
    farmer["livelihood"]["income_sources"] = ["crop_sale"]
    farmer["production"]["land_information"][0].update(kebele="Menena", kebele_code=None)
    result = run(payload, crosswalk)
    assert not result.report.issues
    sections = result.farmers[0].payload["sections"]
    assert sections["farmer_personal_details"][0]["first_name_local"] == "Abeba"
    assert sections["farmer_identity"][0]["rid"] == "2" * 29
    assert sections["farmer_location"][0]["geo_lowest_level_value_id"] == "ET08021918"


def test_live_shape_membership_reference_is_the_heads_not_the_persons(crosswalk):
    payload = record()
    payload["additional_farmers"].append(copy.deepcopy(payload["additional_farmers"][0]))
    for index, farmer in enumerate(payload["additional_farmers"]):
        farmer["membership_reference_id"] = "REF-0001"
        farmer["reference_id"] = f"REF-000{index + 2}"
        farmer["national_id"]["value"] = str(index + 1) * 29
    result = run(payload, crosswalk)
    assert not result.report.issues
    assert [farmer.pula_id for farmer in result.farmers[1:]] == ["REF-0002", "REF-0003"]


def test_location_by_name_tolerates_region_and_zone_spelling(crosswalk):
    payload = record(additional_farmers=[], other_household_members=[])
    payload["farmer"]["location"] = {"region": "Southern", "zone": "Gamo Gofa", "woreda": "Mirab Abaya",
                                     "kebele": "MENENA", "primary_language_code": "am",
                                     "coordinates": [37.5, 6.1]}
    assert not run(payload, crosswalk).report.issues


def test_ambiguous_name_is_refused(crosswalk):
    crosswalk.add_geo(GeoRow("99", "Menena", "ET1", "Mirab Abaya", "ET2", "Other", "ET3", "Other", "k2",
                             "w2", "z2", "r2", "ET1"))
    payload = record(additional_farmers=[], other_household_members=[])
    payload["farmer"]["location"] = {"woreda": "Mirab Abaya", "kebele": "Menena",
                                     "primary_language_code": "am"}
    assert Code.LOCATION_UNMAPPED in codes(run(payload, crosswalk))


@pytest.mark.parametrize(("language", "block"), [("am", "amharic"), ("ti", "other")])
def test_geez_rule_covers_oans_two_languages(crosswalk, language, block):
    payload = record(additional_farmers=[], other_household_members=[])
    payload["farmer"]["location"]["primary_language_code"] = language
    payload["farmer"]["names"][block] = {"given": "Abebe", "family": "Kassa", "grandfather": "Tesfaye"}
    assert Code.CONTRACT_INVALID in codes(run(payload, crosswalk))
    kept = run(payload, crosswalk, non_geez_name_policy="drop")
    assert not kept.report.issues
    assert "first_name_local" not in kept.farmers[0].payload["sections"]["farmer_personal_details"][0]
    assert kept.farmers[0].payload["sections"]["farmer_personal_details"][0]["first_name"] == "Abebe"


def test_latin_local_name_is_fine_for_other_languages(crosswalk):
    payload = record(additional_farmers=[], other_household_members=[])
    payload["farmer"]["location"]["primary_language_code"] = "om"
    payload["farmer"]["names"]["other"] = {"given": "Abebe", "family": "Kassa", "grandfather": "Tesfaye"}
    assert not run(payload, crosswalk).report.issues


def test_farmer_photo_is_kept(crosswalk):
    payload = record(survey_images=[{"label": "field_photo", "url": URL},
                                    {"label": "farmer_photo", "url": URL}])
    head = run(payload, crosswalk).farmers[0]
    assert head.payload["sections"]["farmer_photo"] == [
        {"record_image_document_id": {"__media_ref": "farmer-photo"}}]
    assert [spec.ref for spec in head.media] == ["certificate-land-1", "farmer-photo"]


def test_location_is_written_as_plain_pack_ids(crosswalk):
    location = run(record(), crosswalk).farmers[0].payload["sections"]["farmer_location"][0]
    levels = json.loads(location["geo_code_hierarchy_json"])["hierarchy"]
    assert [level["level_value_id"] for level in levels] == ["ET08", "ET0802", "ET080219", "ET08021918"]
    assert [level["level_mnemonic"] for level in levels] == ["REGION", "ZONE", "WOREDA", "KEBELE"]


def test_invalid_email_is_dropped_not_fatal(crosswalk):
    payload = record(additional_farmers=[], other_household_members=[])
    payload["farmer"]["contact"]["email"] = "not an address"
    result = run(payload, crosswalk)
    assert result.farmers and any("email" in w.field for w in result.report.warnings)
    payload["farmer"]["contact"]["email"] = "A.Kassa@Example.org"
    details = run(payload, crosswalk).farmers[0].payload["sections"]["farmer_personal_details"][0]
    assert details["email"] == "a.kassa@example.org"


def test_every_crosswalk_code_is_in_the_pack(crosswalk):
    assert invalid_codes(crosswalk) == []


def test_a_code_outside_the_pack_is_found(crosswalk):
    crosswalk.add_code("LANGUAGE", "xx", "KLINGON")
    assert invalid_codes(crosswalk) == ["LANGUAGE:xx -> KLINGON"]


def test_no_land_policy(crosswalk):
    payload = record(additional_farmers=[], other_household_members=[])
    payload["farmer"]["production"]["land_information"] = []
    omitted = run(payload, crosswalk)
    assert omitted.farmers[0].payload["sections"]["farmer_crops_intake"] == []
    assert run(payload, crosswalk, no_land_policy="reject").farmers == []


def test_non_head_needs_the_heads_id(crosswalk):
    payload = record(additional_farmers=[], other_household_members=[])
    payload["household"]["is_household_head"] = False
    assert Code.CONTRACT_INVALID in codes(run(payload, crosswalk))
    payload["household"]["registration_links"] = {"member_reference_id": "ET-HEAD-1"}
    farmer = run(payload, crosswalk).farmers[0]
    assert (farmer.role, farmer.head_pula_id) == ("member_of_household", "ET-HEAD-1")
    assert farmer.payload["sections"]["household_information"] == []


@pytest.mark.parametrize(("birthdate", "age", "expected"), [
    ("1990-01-01", None, ("1990-01-01", 36)),
    ("1990-12-01", None, ("1990-12-01", 35)),   # birthday not yet reached this year
    ("1990-01-01", 50, ("1990-01-01", 36)),     # a real birth date wins over a stated age
    (None, 46, ("1980-09-01", 46)),             # age only: 1 September of (2026 - 46)
    (None, "46", ("1980-09-01", 46)),
])
def test_birth_date_and_age_always_travel_together(crosswalk, birthdate, age, expected):
    payload = record()
    payload["farmer"]["demographics"].update(birthdate=birthdate, age=age)
    result = run(payload, crosswalk)
    assert not result.report.issues
    details = result.farmers[0].payload["sections"]["farmer_personal_details"][0]
    assert (details["birth_date"], details["estimated_age"]) == expected
    head = result.farmers[0].payload["sections"]["hh_members"][0]
    assert head["birth_date"] == expected[0]


def test_an_age_out_of_range_gives_no_estimated_birth_date(crosswalk):
    payload = record()
    payload["farmer"]["demographics"].update(birthdate=None, age=12)
    result = run(payload, crosswalk)
    assert any(issue.field.endswith("demographics.age") for issue in result.report.issues)
    details = result.farmers[0].payload["sections"]["farmer_personal_details"][0] if result.farmers else {}
    assert "birth_date" not in details and "estimated_age" not in details


@pytest.mark.parametrize(("sent", "problem"), [
    (None, "is required"),
    ([], "is required"),
    ([6.1, 37.5], "looks like [latitude, longitude]"),
    ([2.35, 48.85], "is not in Ethiopia"),
    (["east", "north"], "must be [longitude, latitude]"),
    ({"latitude": 6.1}, "must be [longitude, latitude]"),
])
def test_the_farm_point_is_required_and_checked(crosswalk, sent, problem):
    payload = record()
    payload["farmer"]["location"]["coordinates"] = sent
    messages = [issue.message for issue in run(payload, crosswalk).report.issues
                if issue.field == "farmer.location.coordinates"]
    assert len(messages) == 1 and problem in messages[0]


def test_the_farm_point_can_be_sent_as_an_object(crosswalk):
    payload = record()
    payload["farmer"]["location"]["coordinates"] = {"longitude": "38.75", "latitude": "9.03"}
    location = run(payload, crosswalk).farmers[0].payload["sections"]["farmer_location"][0]
    assert (location["longitude"], location["latitude"]) == (38.75, 9.03)


def test_an_additional_farmers_own_point_is_kept(crosswalk):
    payload = record()
    payload["additional_farmers"][0]["location"] = {"coordinates": [37.6, 6.2]}
    location = run(payload, crosswalk).farmers[1].payload["sections"]["farmer_location"][0]
    assert (location["longitude"], location["latitude"]) == (37.6, 6.2)


def test_the_farm_point_rule_can_be_switched_off(crosswalk):
    payload = record()
    payload["farmer"]["location"].pop("coordinates")
    result = run(payload, crosswalk, require_coordinates=False)
    assert not result.report.issues
    assert "latitude" not in result.farmers[0].payload["sections"]["farmer_location"][0]


def test_every_farmer_pula_sends_is_flagged_a_farmer(crosswalk):
    result = run(record(), crosswalk)
    assert [farmer.payload["sections"]["farmer_socio_economic_health"][0]["is_farmer"]
            for farmer in result.farmers] == [True, True]
