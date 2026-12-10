from __future__ import annotations

import copy


LAND_INFORMATION_ITEM_TEMPLATE = {
    "ownership_type": "owner",
    "total_land_area": 1.25,
    "land_id": "LAND-0001",
    "kebele_code": "010101001",
    "other_kebele": None,
    "certificate": True,
    "land_certificate_image": {
        "filename": "land-certificate.pdf",
        "data_base64": "JVBERi0xLjcK...",
    },
}

CROP_INFORMATION_ITEM_TEMPLATE = {
    "crop_code": "wheat",
    "crop_date": "2026-03-19",
}

LIVESTOCK_INFORMATION_ITEM_TEMPLATE = {
    "livestock_code": "cow",
    "count": 3,
}

FARMER_TEMPLATE = {
    "reference_id": "ABC-1234-5678-9012-3456-789012",
    "national_id": {
        "type": "uid",
        "value": "1234 5678 9012",
    },
    "names": {
        "english": {
            "given": "ABEBE",
            "family": "KASSA",
            "grandfather": "TESFAYE",
            "full_name": "ABEBE KASSA TESFAYE",
        },
        "amharic": {
            "given": "አበበ",
            "family": "ካሳ",
            "grandfather": "ተስፋዬ",
        },
        "other": {
            "given": None,
            "family": None,
            "grandfather": None,
        },
    },
    "demographics": {
        "gender": "male",
        "birthdate": "1990-01-01",
        "age": None,
        "is_disabled": False,
        "marital_status": "married",
        "education": "intermediary",
        "is_psnp_user": False,
    },
    "contact": {
        "has_personal_phone": True,
        "phones": [
            {
                "number": "251911000111",
                "type": "primary",
            }
        ],
    },
    "location": {
        "region_code": "01",
        "zone_code": "0101",
        "woreda_code": "010101",
        "other_woreda": None,
        "kebele_code": "010101001",
        "other_kebele": None,
        "primary_language_code": "am",
        "coordinates": [38.7578, 8.9806],
    },
    "livelihood": {
        "farming_type": "mixed_farming",
        "income_sources": ["crop", "livestock"],
        "other_income_source": None,
    },
    "production": {
        "land_information": [LAND_INFORMATION_ITEM_TEMPLATE],
        "crop_information": [CROP_INFORMATION_ITEM_TEMPLATE],
        "livestock_information": [LIVESTOCK_INFORMATION_ITEM_TEMPLATE],
    },
}

ADDITIONAL_FARMER_TEMPLATE = {
    "relationship_to_head": "Wife",
    "reference_id": "DEF-1234-5678-9012-3456-789013",
    "national_id": {
        "type": "rid",
        "value": "12345678901234567890123456789",
    },
    "names": {
        "english": {
            "given": "ALMAZ",
            "family": "TESFAYE",
            "grandfather": "BEKELE",
            "full_name": "ALMAZ TESFAYE BEKELE",
        },
        "amharic": {
            "given": "አልማዝ",
            "family": "ተስፋዬ",
            "grandfather": "በቀለ",
        },
        "other": {
            "given": None,
            "family": None,
            "grandfather": None,
        },
    },
    "demographics": {
        "gender": "female",
        "birthdate": "1994-05-10",
        "age": None,
        "is_disabled": False,
        "marital_status": "married",
        "education": "basic",
        "is_psnp_user": False,
    },
    "contact": {
        "has_personal_phone": True,
        "phones": [
            {
                "number": "251922000222",
                "type": "primary",
            }
        ],
    },
    "location": {
        "region_code": "01",
        "zone_code": "0101",
        "woreda_code": "010101",
        "other_woreda": None,
        "kebele_code": "010101001",
        "other_kebele": None,
        "primary_language_code": "am",
        "coordinates": None,
    },
    "livelihood": {
        "farming_type": "mixed_farming",
        "income_sources": ["crop", "livestock"],
        "other_income_source": None,
    },
    "production": {
        "land_information": [
            {
                "ownership_type": "tenant",
                "total_land_area": 0.75,
                "land_id": "LAND-0002",
                "kebele_code": "010101001",
                "other_kebele": None,
                "certificate": True,
                "land_certificate_image": {
                    "filename": "member-land-certificate.pdf",
                    "data_base64": "JVBERi0xLjcK...",
                },
            }
        ],
        "crop_information": [
            {
                "crop_code": "maize",
                "crop_date": "2026-03-19",
            }
        ],
        "livestock_information": [
            {
                "livestock_code": "goat",
                "count": 5,
            }
        ],
    },
}

SECOND_ADDITIONAL_FARMER_TEMPLATE = {
    "relationship_to_head": "Brother",
    "reference_id": "GHI-1234-5678-9012-3456-789014",
    "national_id": {
        "type": "uid",
        "value": "9876 5432 1098",
    },
    "names": {
        "english": {
            "given": "TADESSE",
            "family": "KASSA",
            "grandfather": "TESFAYE",
            "full_name": "TADESSE KASSA TESFAYE",
        },
        "amharic": {
            "given": "ታደሰ",
            "family": "ካሳ",
            "grandfather": "ተስፋዬ",
        },
        "other": {
            "given": None,
            "family": None,
            "grandfather": None,
        },
    },
    "demographics": {
        "gender": "male",
        "birthdate": "1988-11-20",
        "age": None,
        "is_disabled": False,
        "marital_status": "married",
        "education": "higher_education",
        "is_psnp_user": False,
    },
    "contact": {
        "has_personal_phone": True,
        "phones": [
            {
                "number": "251933000333",
                "type": "primary",
            }
        ],
    },
    "location": {
        "region_code": "01",
        "zone_code": "0101",
        "woreda_code": "010101",
        "other_woreda": None,
        "kebele_code": "010101001",
        "other_kebele": None,
        "primary_language_code": "am",
        "coordinates": None,
    },
    "livelihood": {
        "farming_type": "crop_farming",
        "income_sources": ["crop"],
        "other_income_source": None,
    },
    "production": {
        "land_information": [
            {
                "ownership_type": "owner",
                "total_land_area": 0.6,
                "land_id": "LAND-0003",
                "kebele_code": "010101001",
                "other_kebele": None,
                "certificate": True,
                "land_certificate_image": {
                    "filename": "second-farmer-land-certificate.pdf",
                    "data_base64": "JVBERi0xLjcK...",
                },
            }
        ],
        "crop_information": [
            {
                "crop_code": "maize",
                "crop_date": "2026-03-19",
            }
        ],
        "livestock_information": [],
    },
}

RECORD_PAYLOAD_TEMPLATE = {
    "source_metadata": {
        "farm_id": "ET-a043bae1603803a8-1",
    },
    "submission": {
        "submitted_at": "2026-03-19T10:00:00Z",
        "enumerator": {
            "name": "MAVUNO SYNC",
            "external_id": "mavuno-sync",
            "device_id": "mavuno-device-001",
        },
    },
    "household": {
        "is_household_head": True,
        "registration_links": {
            "member_registered": False,
            "head_registered": False,
            "member_reference_id": None,
            "relationship_with_head": None,
            "relationship_to_head": None,
        },
        "summary": {
            "size_of_family": 6,
            "number_of_children": 3,
            "number_of_males": 3,
            "number_of_females": 3,
        },
    },
    "farmer": FARMER_TEMPLATE,
    "additional_farmers": [
        ADDITIONAL_FARMER_TEMPLATE,
        SECOND_ADDITIONAL_FARMER_TEMPLATE,
    ],
}

BATCH_TEMPLATE = {
    "batch_reference": "mavuno-batch-2026-03-19-001",
    "import_xmlid": "g2p_odk_importer_ati.fp_odk_import",
    "chunk_size": 10,
    "stop_on_error": False,
    "records": [
        {
            "record_id": "mavuno-0001",
            "payload": RECORD_PAYLOAD_TEMPLATE,
        }
    ],
}

TEMPLATE_NOTES = [
    "This is the public Mavuno payload structure. It is intentionally grouped by submission, household, and farmer data.",
    "The main farmer is in payload.farmer. Do not use primary_farmer.",
    "land_information, crop_information, and livestock_information stay inside each farmer under production.",
    "additional_farmers is an array and can contain two or more farmers when the main farmer is the household head.",
    "Each additional farmer uses the same clean structure as farmer plus relationship_to_head.",
    "The API maps this clean structure to the ATI importer's internal field layout before storing it.",
    "Certificates can be sent inline as {filename, data_base64}.",
]


def build_record_payload_template():
    return copy.deepcopy(RECORD_PAYLOAD_TEMPLATE)


def build_batch_template():
    return copy.deepcopy(BATCH_TEMPLATE)


def build_template_response(import_xmlid: str):
    return {
        "source": "mavuno",
        "import_xmlid": import_xmlid,
        "batch_request_template": build_batch_template(),
        "record_payload_template": build_record_payload_template(),
        "farmer_template": copy.deepcopy(FARMER_TEMPLATE),
        "additional_farmer_template": copy.deepcopy(ADDITIONAL_FARMER_TEMPLATE),
        "notes": copy.deepcopy(TEMPLATE_NOTES),
    }
