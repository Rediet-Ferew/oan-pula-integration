"""Synthetic records. Names, ids and numbers are invented; nothing here is real farmer data."""
import copy
from typing import Any

PDF = b"%PDF-1.7 synthetic"
URL = "https://pula-media.s3.amazonaws.com/cert-1.pdf?X-Amz-Signature=secret&X-Amz-Expires=604800"
# Owned land must carry a certificate image; inline, so a test needs no file server.
INLINE_CERTIFICATE = {"filename": "cert.pdf", "data_base64": "JVBERi0xLjcgc3ludGhldGlj"}  # base64 of PDF

FARMER: dict[str, Any] = {
    "reference_id": "REF-0001",
    "national_id": {"type": "uid", "value": "1111 2222 3333"},
    "names": {"english": {"given": "Abebe", "family": "Kassa", "grandfather": "Tesfaye"},
              "amharic": {"given": "አበበ", "family": "ካሳ", "grandfather": "ተስፋዬ"}},
    "demographics": {"gender": "male", "birthdate": "1990-01-01", "marital_status": "married",
                     "education": "intermediary (9-12)", "is_psnp_user": False, "is_disabled": False},
    "contact": {"has_personal_phone": True,
                "phones": [{"number": "251911000111", "type": "other"},
                           {"number": "+251911000111", "type": "primary"},
                           {"number": "0922000222", "type": "primary"}]},
    "location": {"region_code": "ET08", "zone_code": "ET0802", "woreda_code": "ET080219",
                 "kebele_code": "70203888013", "primary_language_code": "am",
                 "coordinates": [37.5, 6.1]},
    "livelihood": {"farming_type": "mixed_farming", "income_sources": ["mixed_farming"]},
    "production": {
        "land_information": [{"land_id": "LAND-1", "ownership_type": "owner", "total_land_area": 1.25,
                              "kebele_code": "70203888013", "certificate": True,
                              "land_certificate_image": URL}],
        "crop_information": [{"crop_code": "wheat", "crop_date": "2026-03-19"},
                             {"crop_code": "Wheat", "crop_date": "2026-04-01"}],
        "livestock_information": [{"livestock_code": "goat", "count": 3},
                                  {"livestock_code": "goat", "count": 2}],
        "inputs": {"uses_fertilizer": True},
        "machinery": {"has_access": True, "types": ["tractor", "hovercraft"]},
        "crop_water_sources": ["rainfall"],
    },
    "memberships": {"primary_cooperative": {"is_member": True, "code": "COOP-9"}},
}

RECORD: dict[str, Any] = {
    "source_metadata": {"farm_id": "ET-0001-1"},
    "submission": {"submitted_at": "2026-08-13T16:31:21Z",
                   "enumerator": {"name": "Test Enumerator", "external_id": "enum-7"}},
    "household": {"is_household_head": True,
                  "summary": {"size_of_family": 3, "number_of_children": 1, "number_of_males": 2,
                              "number_of_females": 1}},
    "farmer": FARMER,
    "additional_farmers": [{
        "relationship_to_head": "Wife", "reference_id": "ET-0001-1-w",
        "national_id": {"type": "rid", "value": "1" * 29},
        "names": {"english": {"given": "Almaz", "family": "Tesfaye", "grandfather": "Bekele"},
                  "amharic": {"given": "አልማዝ", "family": "ተስፋዬ", "grandfather": "በቀለ"}},
        "demographics": {"gender": "female", "age": 34, "marital_status": "married", "education": "basic",
                         "is_psnp_user": "no"},
        "contact": {"phones": [{"number": "251933000333", "type": "primary"}]},
        "location": {},
        "livelihood": {"farming_type": "crop_farming", "income_sources": ["crop"]},
    }],
    "other_household_members": [{"relationship_to_head": "Son", "gender": "male", "birthdate": "2010-05-12",
                                 "names": {"english_full_name": "Dawit Abebe Kassa"}}],
}


def record(**overrides: Any) -> dict[str, Any]:
    result = copy.deepcopy(RECORD)
    result.update(overrides)
    return result


def single(farm_id: str = "ET-0002-1", fin: str = "444455556666") -> dict[str, Any]:
    """A head with no one else in the household."""
    result = record(additional_farmers=[], other_household_members=[])
    result["source_metadata"]["farm_id"] = farm_id
    result["farmer"]["national_id"]["value"] = fin
    result["farmer"]["production"]["land_information"][0]["land_certificate_image"] = dict(INLINE_CERTIFICATE)
    return result
