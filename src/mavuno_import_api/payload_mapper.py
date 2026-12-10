from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

_LAND_OWNERSHIP_VALUES = {"owner", "tenant", "family_gift"}
# Only accepted when "ownership_type" is listed in MAVUNO_RELAXED_VALIDATIONS.
_RELAXED_LAND_OWNERSHIP_VALUES = {"crop_share"}
MAX_LAND_AREA_HECTARES = 50

# Field names that MAVUNO_RELAXED_VALIDATIONS understands.
RELAX_TOTAL_LAND_AREA = "total_land_area"  # allows total_land_area == 0
RELAX_OWNERSHIP_TYPE = "ownership_type"  # allows crop_share / crop_sharing


def _relaxed_validations() -> frozenset[str]:
    from .config import get_settings

    return get_settings().relaxed_validations


def _normalize_ownership_for_validation(value: Any) -> str:
    text = str(value or "").strip().lower().replace(" ", "_") or "owner"
    if text in {"rental", "renting"}:
        return "tenant"
    if text in {"crop_share", "crop_sharing"}:
        return "crop_share"
    return text


def _validate_raw_land_item(item: dict[str, Any], relaxed: frozenset[str] | None = None) -> None:
    if not isinstance(item, dict):
        raise ValueError("Each land_information entry must be an object.")
    if relaxed is None:
        relaxed = _relaxed_validations()

    allowed_ownership = set(_LAND_OWNERSHIP_VALUES)
    if RELAX_OWNERSHIP_TYPE in relaxed:
        allowed_ownership |= _RELAXED_LAND_OWNERSHIP_VALUES

    ownership_raw = item.get("ownership_type")
    ownership = _normalize_ownership_for_validation(ownership_raw)
    if ownership not in allowed_ownership:
        raise ValueError(
            f"land_information ownership_type must be one of {sorted(allowed_ownership)}: {ownership_raw!r}"
        )

    land_id = item.get("land_id")
    area = item.get("total_land_area")
    is_number = isinstance(area, (int, float)) and not isinstance(area, bool)
    if is_number and area == 0 and RELAX_TOTAL_LAND_AREA in relaxed:
        has_positive_area = True  # zero area allowed by MAVUNO_RELAXED_VALIDATIONS
    else:
        has_positive_area = is_number and area > 0
    if has_positive_area and area > MAX_LAND_AREA_HECTARES:
        raise ValueError(
            f"land_information total_land_area must not exceed {MAX_LAND_AREA_HECTARES} hectares: {area!r}"
        )

    if ownership == "owner":
        if not land_id:
            raise ValueError("Owned land_information entries must include land_id.")
        if not has_positive_area:
            raise ValueError(f"Owned land_information entries must have total_land_area greater than 0: {area!r}")
        kebele = _first_present(item, "kebele_code", "kebele")
        if not kebele:
            raise ValueError("Owned land_information entries must include a kebele.")
        if not item.get("land_certificate_image") and not item.get("certificate"):
            raise ValueError("Owned land_information entries must include a land certificate image.")
    else:
        if not has_positive_area:
            raise ValueError(f"land_information entries must have total_land_area greater than 0: {area!r}")
        if not land_id:
            logger.warning(
                "land_information entry has ownership_type=%s but no land_id; continuing without one.",
                ownership,
            )


LEGACY_TOP_LEVEL_KEYS = {
    "hh_is_household_head",
    "has_national_id",
    "given_name",
    "family_name",
    "odk_reference_id",
}


def normalize_batch_record(record: dict[str, Any]) -> dict[str, Any]:
    payload = record.get("payload")
    if not isinstance(payload, dict):
        return record

    normalized = dict(record)
    normalized["payload"] = normalize_payload(payload)
    return normalized


def normalize_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if LEGACY_TOP_LEVEL_KEYS & payload.keys():
        normalized = dict(payload)
        normalized["hh_income_type"] = _join_income_source_codes(payload.get("hh_income_type"))
        return normalized
    if "farmer" in payload or "primary_farmer" in payload or "submission" in payload or "household" in payload:
        return structured_to_legacy_payload(payload)
    return payload


def structured_to_legacy_payload(payload: dict[str, Any]) -> dict[str, Any]:
    submission = payload.get("submission") or {}
    household = payload.get("household") or {}
    farmer = payload.get("farmer") or payload.get("primary_farmer") or {}
    registration_links = household.get("registration_links") or {}
    household_summary = household.get("summary") or {}
    enumerator = submission.get("enumerator") or {}

    result = {}
    result["submission_time"] = submission.get("submitted_at")
    result["odk_submission_date"] = submission.get("submitted_at")
    result["hh_is_household_head"] = to_yes_no(household.get("is_household_head"))
    result["member_registered"] = to_yes_no(registration_links.get("member_registered"))
    result["head_registered"] = to_yes_no(registration_links.get("head_registered"))
    result["member_reference_id"] = registration_links.get("member_reference_id")
    result["relationship_with_head"] = registration_links.get("relationship_with_head")
    result["relationship_to_head"] = registration_links.get("relationship_to_head")
    result["size_of_family"] = household_summary.get("size_of_family")
    result["number_of_children_in_family"] = household_summary.get("number_of_children")
    result["number_of_males_in_family"] = household_summary.get("number_of_males")
    result["number_of_females_in_family"] = household_summary.get("number_of_females")
    result["data_enumerator_name"] = enumerator.get("name")
    result["data_enumerator_odk_id"] = submission.get("response_id") or enumerator.get("external_id")
    result["data_enumerator_deviceid"] = enumerator.get("device_id")
    result["data_enumerator_coordinator"] = enumerator.get("coordinator")
    result["data_enumerator_organization"] = enumerator.get("organization")
    result["data_enumerator_app_version"] = enumerator.get("app_version")
    result["mavuno_response_id"] = submission.get("response_id")
    result["boxes_pula_id"] = submission.get("boxes_pula_id")
    result.update(_map_farmer(farmer, is_member=False))
    result["additional_farmers"] = [
        _map_additional_farmer(farmer) for farmer in payload.get("additional_farmers") or []
    ]
    result["survey_images"] = payload.get("survey_images") or []
    result["mavuno_source_metadata"] = payload.get("source_metadata") or {}
    if "other_household_members" in payload:
        result["other_household_members"] = [
            _map_other_household_member(member) for member in payload.get("other_household_members") or []
        ]
    return result


def _map_additional_farmer(farmer: dict[str, Any]) -> dict[str, Any]:
    mapped = _map_farmer(farmer, is_member=True)
    mapped["household_relationship"] = farmer.get("relationship_to_head")
    mapped["membership_reference_id"] = farmer.get("membership_reference_id")
    mapped["mavuno_source_metadata"] = farmer.get("source_metadata") or {}
    mapped["hh_is_household_head"] = to_yes_no(farmer.get("is_household_head", False))
    return mapped


def _map_farmer(farmer: dict[str, Any], is_member: bool) -> dict[str, Any]:
    names = farmer.get("names") or {}
    english = names.get("english") or {}
    amharic = names.get("amharic") or {}
    other = _other_language_names(names)
    demographics = farmer.get("demographics") or {}
    contact = farmer.get("contact") or {}
    location = farmer.get("location") or {}
    livelihood = farmer.get("livelihood") or {}
    memberships = farmer.get("memberships") or {}
    production = farmer.get("production") or {}
    national_id = farmer.get("national_id") or {}

    result = {
        "given_name": english.get("given"),
        "family_name": english.get("family"),
        "gf_name_eng": english.get("grandfather"),
        "name": _compose_full_name(english),
        "first_name_amh": amharic.get("given"),
        "family_name_amh": amharic.get("family"),
        "gf_name_amh": amharic.get("grandfather"),
        "first_name_other": other.get("given"),
        "family_name_other": other.get("family"),
        "gf_name_other": other.get("grandfather"),
        "gender": demographics.get("gender"),
        "birthdate": demographics.get("birthdate"),
        "age": demographics.get("age"),
        "has_personal_phone": to_yes_no(contact.get("has_personal_phone")),
        "phone_ids": _map_phones(contact.get("phones") or []),
        "email": contact.get("email"),
        "region": _first_present(location, "region_code", "region"),
        "zone": _first_present(location, "zone_code", "zone"),
        "woreda": _first_present(location, "woreda_code", "woreda"),
        "other_woreda": location.get("other_woreda"),
        "kebele": _first_present(location, "kebele_code", "kebele"),
        "other_kebele": location.get("other_kebele"),
        "primary_Language": location.get("primary_language_code"),
        "farming_type": livelihood.get("farming_type"),
        "is_disabled": to_yes_no(demographics.get("is_disabled")),
        "martial_status": demographics.get("marital_status"),
        "education": demographics.get("education"),
        "is_psnp_user": to_yes_no(demographics.get("is_psnp_user")),
        "hh_income_type": _join_income_source_codes(livelihood.get("income_sources")),
        "other_income_type": livelihood.get("other_income_source"),
        "is_member_of_primary_cooperative": to_yes_no(
            (memberships.get("primary_cooperative") or {}).get("is_member")
        ),
        "primary_cooperatives": (memberships.get("primary_cooperative") or {}).get("code"),
        "other_primary_cooperative": (memberships.get("primary_cooperative") or {}).get("other_name"),
        "is_member_of_cooperative_union": to_yes_no(
            (memberships.get("cooperative_union") or {}).get("is_member")
        ),
        "cooperative_unions": (memberships.get("cooperative_union") or {}).get("code"),
        "other_coop_union": (memberships.get("cooperative_union") or {}).get("other_name"),
        "is_member_in_farmer_cluster": to_yes_no((memberships.get("farmer_cluster") or {}).get("is_member")),
        "primary_commodity": (memberships.get("farmer_cluster") or {}).get("primary_commodity"),
        "role_in_farmer_cluster": (memberships.get("farmer_cluster") or {}).get("role"),
        "crop_water_sources": _join_codes(production.get("crop_water_sources")),
        "livestock_water_sources": _join_codes(production.get("livestock_water_sources")),
        "do_you_use_fertilizer": to_yes_no((production.get("inputs") or {}).get("uses_fertilizer")),
        "do_you_use_pesticide": to_yes_no((production.get("inputs") or {}).get("uses_pesticide")),
        "do_you_use_insecticide": to_yes_no((production.get("inputs") or {}).get("uses_insecticide")),
        "do_you_use_improved_seed": to_yes_no((production.get("inputs") or {}).get("uses_improved_seed")),
        "access_to_machinery": to_yes_no((production.get("machinery") or {}).get("has_access")),
        "type_of_machinery": _join_codes((production.get("machinery") or {}).get("types")),
        "finance_accesses": _join_codes((production.get("finance") or {}).get("sources")),
        "has_finance_access": to_yes_no((production.get("finance") or {}).get("has_access")),
        "is_farmer": to_yes_no(farmer.get("is_farmer", True)),
        "odk_reference_id": farmer.get("reference_id"),
        "land_information_ids": _map_land_information(production.get("land_information") or [], is_member=is_member),
        "crop_information_ids": _map_crop_information(production.get("crop_information") or [], is_member=is_member),
        "livestock_information_ids": _map_livestock_information(
            production.get("livestock_information") or [], is_member=is_member
        ),
    }

    if not is_member:
        result["farmer_location"] = _map_coordinates(location.get("coordinates"))

    result.update(_map_national_id(national_id))
    return result


def _map_national_id(national_id: dict[str, Any]) -> dict[str, Any]:
    value = national_id.get("value")
    id_type = (national_id.get("type") or "").lower()
    if not value or not id_type:
        return {
            "has_national_id": None,
            "uid": None,
            "rid": None,
            "fan": None,
        }
    if id_type == "uid":
        return {
            "has_national_id": "yes",
            "uid": value,
            "rid": None,
            "fan": None,
        }
    if id_type == "fan":
        return {
            "has_national_id": "yes",
            "uid": None,
            "rid": None,
            "fan": value,
        }
    return {
        "has_national_id": "no",
        "uid": None,
        "rid": value,
        "fan": None,
    }


def _map_phones(phones: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "phone_no": phone.get("number"),
            "phone_type": phone.get("type"),
        }
        for phone in phones
        if phone.get("number")
    ]


def _map_coordinates(coordinates: Any) -> dict[str, Any] | None:
    if isinstance(coordinates, list) and len(coordinates) >= 2:
        return {
            "type": "Point",
            "coordinates": [coordinates[0], coordinates[1]],
        }
    if isinstance(coordinates, dict):
        longitude = coordinates.get("longitude")
        latitude = coordinates.get("latitude")
        if longitude is not None and latitude is not None:
            return {
                "type": "Point",
                "coordinates": [longitude, latitude],
            }
    return None


def _map_land_information(items: list[dict[str, Any]], is_member: bool) -> list[dict[str, Any]]:
    mapped = []
    for item in items:
        _validate_raw_land_item(item)
        ownership = _normalize_ownership_for_validation(item.get("ownership_type"))
        if is_member:
            mapped.append(
                {
                    "hh_member_land_ownership": ownership,
                    "hh_member_total_land_area": item.get("total_land_area"),
                    "hh_member_land_id": item.get("land_id"),
                    "hh_member_land_kebele": _first_present(item, "kebele_code", "kebele"),
                    "hh_member_other_land_kebele": item.get("other_kebele"),
                    "hh_member_land_certificate": item.get("land_certificate_image"),
                    "hh_member_land_certificate_provided": item.get("certificate"),
                    "hh_member_land_narlais_match": item.get("narlais_match"),
                }
            )
        else:
            mapped.append(
                {
                    "land_ownership": ownership,
                    "total_land_area": item.get("total_land_area"),
                    "land_id": item.get("land_id"),
                    "land_kebele": _first_present(item, "kebele_code", "kebele"),
                    "other_land_kebele": item.get("other_kebele"),
                    "land_certificate": item.get("land_certificate_image"),
                    "land_certificate_provided": item.get("certificate"),
                    "land_narlais_match": item.get("narlais_match"),
                }
            )
    return mapped


def map_land_information(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _map_land_information(items, is_member=False)


def _map_crop_information(items: list[dict[str, Any]], is_member: bool) -> list[dict[str, Any]]:
    mapped = []
    for item in items:
        if is_member:
            mapped.append(
                {
                    "hh_member_crop_name": item.get("crop_code"),
                    "hh_member_crop_date": item.get("crop_date"),
                }
            )
        else:
            mapped.append(
                {
                    "crop_name": item.get("crop_code"),
                    "crop_date": item.get("crop_date"),
                }
            )
    return mapped


def _map_livestock_information(items: list[dict[str, Any]], is_member: bool) -> list[dict[str, Any]]:
    mapped = []
    for item in items:
        if is_member:
            mapped.append(
                {
                    "hh_member_animal": item.get("livestock_code"),
                    "hh_member_num_animals": item.get("count"),
                }
            )
        else:
            mapped.append(
                {
                    "animal": item.get("livestock_code"),
                    "num_animals": item.get("count"),
                }
            )
    return mapped


def _map_other_household_member(member: dict[str, Any]) -> dict[str, Any]:
    names = member.get("names") or {}
    return {
        "name": names.get("english_full_name"),
        "membership_reference_id": member.get("membership_reference_id") or member.get("reference_id"),
        "name_amharic": names.get("amharic_full_name"),
        "name_other": names.get("other_full_name"),
        "gender": member.get("gender"),
        "household_relationship": member.get("relationship_to_head"),
        "birthdate_ec": member.get("birthdate"),
        "hh_is_household_head": to_yes_no(False),
        "is_farmer": to_yes_no(member.get("is_farmer", False)),
    }


def _compose_full_name(english: dict[str, Any]) -> str | None:
    full_name = english.get("full_name")
    if full_name:
        return full_name
    parts = [english.get("given"), english.get("family"), english.get("grandfather")]
    parts = [part for part in parts if part]
    return " ".join(parts) if parts else None


def _first_present(data: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return value
    return None


def _other_language_names(names: dict[str, Any]) -> dict[str, Any]:
    other = names.get("other") or {}
    if any(other.get(key) not in (None, "") for key in ("given", "family", "grandfather", "full_name")):
        return other

    for language_key, language_names in names.items():
        if language_key in {"english", "amharic", "other"}:
            continue
        if isinstance(language_names, dict):
            return language_names

    return {}


def _join_codes(values: Any) -> str | None:
    if values is None:
        return None
    if isinstance(values, str):
        return values
    if isinstance(values, list):
        cleaned = [str(value) for value in values if value not in (None, "")]
        return " ".join(cleaned) if cleaned else None
    return str(values)


def _join_income_source_codes(values: Any) -> str | None:
    """Map Mavuno's mixed-farming income option to Odoo's two income lookups."""
    if values is None:
        return None

    raw_values = values.split() if isinstance(values, str) else values
    if not isinstance(raw_values, list):
        raw_values = [raw_values]

    codes: list[str] = []
    for value in raw_values:
        if value in (None, ""):
            continue
        normalized_value = str(value).strip().lower()
        if normalized_value == "mixed_farming":
            expanded = ("crop", "livestock")
        elif normalized_value in {"government_ngo_support", "gov_ngo"}:
            expanded = ("gov_ngo",)
        else:
            expanded = (str(value),)
        for code in expanded:
            if code not in codes:
                codes.append(code)

    return " ".join(codes) if codes else None


def to_yes_no(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "yes" if value else "no"
    value_str = str(value).strip().lower()
    if value_str in {"yes", "true", "1"}:
        return "yes"
    if value_str in {"no", "false", "0"}:
        return "no"
    return value_str
