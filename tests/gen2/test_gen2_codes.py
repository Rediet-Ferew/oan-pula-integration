"""Coded values are the registry's Master Data's own, whichever way it writes them."""
import copy

import pytest
from gen2_records import record
from test_gen2_mapping import codes, crosswalk, run  # noqa: F401

from mavuno_import_api.gen2.crosswalk.codes import FIELDS, LISTS, CodeLists, fetch_lists
from mavuno_import_api.gen2.crosswalk.guard import pack_lists
from mavuno_import_api.gen2.errors import Code

# The lists of a registry on the Gen1 codes.
GEN1 = {
    "GENDER": ["Male", "Female"], "MARITAL_STATUS": ["single", "married", "divorced", "widowed"],
    "EDUCATION_LEVEL": ["illiterate", "read_write", "basic", "intermediary", "higher_education"],
    "LANGUAGE": ["Amharic", "Afaan Oromoo", "Tigrinya", "Other"],
    "FARMING_TYPE": ["crop_farming", "livestock_farming", "mixed_farming"],
    "PHONE_NUMBER_TYPE": ["primary", "secondary", "other"],
    "SOURCE_OF_INCOME": ["crop", "livestock", "gov_ngo", "shop", "other"],
    "RELATIONSHIP_TO_HEAD": ["Head", "Wife - Head", "Husband - Head", "Son", "Daughter", "Other"],
    "LAND_OWNERSHIP_TYPE": ["owner", "tenant", "crop_share", "hybrid"],
    "LAND_SIZE_UNIT": ["HECTARE"], "CROP_END_USE": ["FOOD_HUMAN_CONSUMPTION"],
    "CROP_COMMODITY": ["wheat", "maize", "rice"], "LIVESTOCK_TYPE": ["goat", "cattle"],
    "FARM_MACHINERY": ["tractor"], "FINANCE_ACCESS_TYPE": ["loan"], "WATER_SOURCE": ["rainfall"],
    "FARMER_CLUSTER_ROLE": ["lead", "member"],
}


@pytest.fixture
def gen1(crosswalk):  # noqa: F811
    crosswalk.lists = CodeLists(GEN1)
    return crosswalk


def coded(result):
    """list -> every value sent on it."""
    found = {}
    for farmer in result.farmers:
        for section, fields in FIELDS.items():
            for row in farmer.payload["sections"].get(section) or []:
                for field, name in fields.items():
                    value = row.get(field)
                    values = value if isinstance(value, list) else [value] if value else []
                    found.setdefault(name, set()).update(values)
    return found


def test_a_registry_on_the_gen1_codes_gets_them(gen1):
    result = run(record(), gen1)
    assert result.report.issues == []
    for name, values in coded(result).items():
        assert values <= set(GEN1[name]), name
    head = result.farmers[0].payload["sections"]
    person = head["farmer_personal_details"][0]
    assert (person["gender"], person["education_level"], person["farming_type"],
            person["language_spoken"]) == ("Male", "intermediary", "mixed_farming", "Amharic")
    assert head["farmer_crops_intake"][0]["commodity"] == "wheat"
    assert head["farmer_lands"][0]["land_ownership_type"] == "owner"
    assert [m.get("relationship_to_the_head") for m in head["hh_members"]] == [None, "Wife - Head", "Son"]
    counts = head["household_information"][0]
    assert (counts["number_of_male_members"], counts["number_of_female_members"]) == (2, 1)


def test_a_registry_on_the_pack_gets_the_packs(crosswalk):  # noqa: F811
    before = run(record(), crosswalk)
    crosswalk.lists = CodeLists({name: sorted(values) for name, values in pack_lists().items()})
    after = run(record(), crosswalk)
    assert after.report.issues == []
    assert [f.payload for f in after.farmers] == [f.payload for f in before.farmers]


def test_a_value_the_registry_lacks_is_reported_not_sent(gen1):
    gen1.lists = CodeLists({**GEN1, "EDUCATION_LEVEL": ["illiterate"]})
    result = run(record(), gen1)
    assert result.farmers == [] and codes(result) == {Code.CODE_UNMAPPED}
    issue = result.report.issues[0]
    assert "EDUCATION_LEVEL" in issue.message and "education_level" in issue.field


def test_machinery_the_registry_lacks_is_dropped(gen1):
    gen1.lists = CodeLists({**GEN1, "FARM_MACHINERY": ["planter"]})
    result = run(record(), gen1)
    assert result.report.issues == []
    row = result.farmers[0].payload["sections"]["farmer_farm_inputs_intake"][0]
    assert "machinery_types" not in row and "machinery_type" not in row
    assert Code.CODE_UNMAPPED in {warning.code for warning in result.report.warnings}


def test_owned_land_still_needs_its_certificate(gen1):
    payload = copy.deepcopy(record())
    payload["farmer"]["production"]["land_information"][0].pop("land_certificate_image")
    assert codes(run(payload, gen1)) == {Code.CONTRACT_INVALID}


def test_a_value_the_registry_holds_needs_no_mapping(gen1):
    payload = copy.deepcopy(record())
    payload["farmer"]["production"]["crop_information"][0]["crop_code"] = "Rice"
    result = run(payload, gen1)
    assert result.report.issues == []
    assert result.farmers[0].payload["sections"]["farmer_crops_intake"][0]["commodity"] == "rice"


def test_a_list_master_data_does_not_hold_is_not_judged(gen1):
    gen1.lists = CodeLists({**GEN1, "CROP_END_USE": []})
    assert run(record(), gen1).report.issues == []


@pytest.mark.parametrize("wrap", [lambda rows: rows, lambda rows: {"attribute_values": rows}])
def test_every_list_is_read(wrap):
    lists = fetch_lists(lambda path, payload: wrap([{"value_code": code}
                                                    for code in GEN1[payload["attribute_id"]]]))
    assert set(GEN1) == set(LISTS) and len(lists) == len(LISTS)
    assert lists.find("GENDER", "FEMALE") == "Female"
