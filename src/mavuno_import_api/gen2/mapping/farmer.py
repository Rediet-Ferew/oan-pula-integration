"""A Pula record as OAN intake sections: pure functions, no I/O.

The output mirrors what oan-extension's odk/transform.py builds, so the same
section saves and finalize checks apply. Everything OAN refuses at finalize is
reported here first, so most bad data never reaches a reviewer. A land row
carries `land_ref` and its children `link_land_ref`; the registry enricher turns
both into the land's UUID.
"""
import json
from dataclasses import replace
from datetime import date
from typing import Any

from ..config import Settings
from ..contract.models import AdditionalFarmer, Farmer, FarmerRecord, Land, LandUpdateRecord, NameParts
from ..crosswalk.table import Crosswalk, GeoRow
from ..errors import Code
from ..normalise.text import (
    age_today,
    birth_date_from_age,
    clean,
    digits,
    is_ethiopic,
    is_valid_name,
    national_phone,
    parse_date,
    to_bool,
    token,
    valid_email,
)
from .codes import use_registry_codes
from .household import household_sections
from .result import MappedFarmer, MappedRecord, MediaSpec, Report, compact

# The farmer intake form's sections on develop (farmer-extension odk/transform.py SECTIONS).
SECTIONS = ("farmer_household_lookup", "farmer_identity", "farmer_personal_details", "farmer_photo",
            "farmer_phones", "farmer_socio_economic_health", "household_information", "hh_members",
            "farmer_location", "farmer_lands", "farmer_crops_intake", "farmer_farm_inputs_intake",
            "farmer_livestock_intake", "farmer_membership", "farmer_documents")

# oan-extension derived.py: ETHIOPIC_SCRIPT_LANGUAGES
ETHIOPIC_SCRIPT_LANGUAGES = frozenset({"AMHARIC", "TIGRINYA"})
MAX_PULA_ID = 64
MAX_LAND_ID = 50
MIN_LAND_HECTARES = 0.01


# Ethiopia's extent, with a margin for border kebeles.
ETHIOPIA_LONGITUDE = (32.9, 48.1)
ETHIOPIA_LATITUDE = (3.3, 15.0)


def in_ethiopia(longitude: float, latitude: float) -> bool:
    return (ETHIOPIA_LONGITUDE[0] <= longitude <= ETHIOPIA_LONGITUDE[1]
            and ETHIOPIA_LATITUDE[0] <= latitude <= ETHIOPIA_LATITUDE[1])


class FarmerMapper:
    def __init__(self, crosswalk: Crosswalk, settings: Settings, report: Report, today: date) -> None:
        self.crosswalk, self.settings, self.report, self.today = crosswalk, settings, report, today

    def code(self, attribute: str, value: object, path: str, *, required: bool = False) -> str | None:
        if clean(value) is None:
            if required:
                self.report.error(Code.CONTRACT_INVALID, path, "is required")
            return None
        mapped = self.crosswalk.code(attribute, value)
        if mapped is None:
            self.report.error(Code.CODE_UNMAPPED, path, f"{value!r} has no {attribute} mapping")
        return mapped

    def required_bool(self, value: object, path: str) -> bool | None:
        result = to_bool(value)
        if result is None:
            self.report.error(Code.CONTRACT_INVALID, path, "must be true or false")
        return result

    def names(self, farmer: Farmer, language_code: str | None, path: str) -> dict[str, Any]:
        english = farmer.names.english
        for part, label in ((english.given, "given"), (english.family, "family"),
                            (english.grandfather, "grandfather")):
            text = clean(part)
            if text is None or len(text) < 2 or not is_valid_name(text):
                self.report.error(Code.CONTRACT_INVALID, f"{path}.names.english.{label}",
                                  "is required: letters, spaces, hyphens and apostrophes only")
        amharic = token(language_code) == "am"
        local: NameParts | None = farmer.names.amharic if amharic else farmer.names.local()
        block = "amharic" if amharic else "other"
        language = self.code("LANGUAGE", language_code, f"{path}.location.primary_language_code",
                             required=True)
        parts = ((local.given, "given"), (local.family, "family"), (local.grandfather, "grandfather")) \
            if local else ((None, "given"), (None, "family"), (None, "grandfather"))
        for part, label in parts:
            text = clean(part)
            if text is None:
                self.report.error(Code.CONTRACT_INVALID, f"{path}.names.{block}.{label}",
                                  "a local-language name is required")
            elif not is_valid_name(text):
                self.report.error(Code.CONTRACT_INVALID, f"{path}.names.{block}.{label}",
                                  "letters, spaces, hyphens and apostrophes only")
        if (language or "").upper() in ETHIOPIC_SCRIPT_LANGUAGES and any(
                (text := clean(part)) and not is_ethiopic(text) for part, _ in parts):
            if self.settings.non_geez_name_policy == "reject":
                self.report.error(Code.CONTRACT_INVALID, f"{path}.names.{block}",
                                  f"{language} names must be in Ge'ez script")
            else:
                # OAN's local names are optional; the English names stay.
                self.report.warn(Code.CONTRACT_INVALID, f"{path}.names.{block}",
                                 f"{language} names not in Ge'ez script were dropped")
                local = None
        return compact({
            "first_name": clean(english.given), "middle_name": clean(english.family),
            "last_name": clean(english.grandfather),
            "first_name_local": clean(local.given) if local else None,
            "middle_name_local": clean(local.family) if local else None,
            "last_name_local": clean(local.grandfather) if local else None,
            "language_spoken": language, "local_language": language})

    def national_id(self, farmer: Farmer, path: str) -> dict[str, Any]:
        kind = token(farmer.national_id.type) if farmer.national_id else None
        value = digits(farmer.national_id.value) if farmer.national_id else ""
        if not kind or not value:
            self.report.error(Code.ID_INVALID, f"{path}.national_id", "type and value are required")
            return {}
        lengths = {"uid": 12, "fan": 16, "rid": 29, "fayda_qr": 29}
        if kind not in lengths:
            self.report.error(Code.ID_INVALID, f"{path}.national_id.type", f"unknown type {kind!r}")
            return {}
        if not value.isdigit() or len(value) != lengths[kind]:
            self.report.error(Code.ID_INVALID, f"{path}.national_id.value",
                              f"{kind} must be exactly {lengths[kind]} digits")
            return {}
        if kind in ("uid", "fan"):
            return {"foundational_id": value, "has_national_id": True}
        return {"rid": value, "has_national_id": False}

    def demographics(self, farmer: Farmer, path: str) -> dict[str, Any]:
        details = farmer.demographics
        birth = parse_date(details.birthdate)
        if details.birthdate and birth is None:
            self.report.error(Code.CONTRACT_INVALID, f"{path}.demographics.birthdate",
                              "must be a Gregorian ISO date")
        elif birth and birth > self.today:
            self.report.error(Code.CONTRACT_INVALID, f"{path}.demographics.birthdate",
                              "cannot be in the future")
        age = None
        if birth is not None:
            # The age always follows from a real birth date, so the registry's rule that the two
            # agree within a year holds; an age sent alongside is not used.
            age = age_today(birth, self.today)
        elif not details.birthdate:
            try:
                age = int(str(details.age))
            except ValueError:
                age = None
            if age is None or not 15 <= age <= 100:
                self.report.error(Code.CONTRACT_INVALID, f"{path}.demographics.age",
                                  "birthdate, or an age from 15 to 100, is required")
                age = None
            else:
                # Only an age: an estimated birth date, so the record has one like everyone else.
                birth = birth_date_from_age(age, self.today)
        # birth_date_ec is left to the registry, which converts every birth_date it stores.
        return compact({
            "gender": self.code("GENDER", details.gender, f"{path}.demographics.gender", required=True),
            "birth_date": birth.isoformat() if birth else None, "estimated_age": age,
            "marital_status": self.code("MARITAL_STATUS", details.marital_status,
                                        f"{path}.demographics.marital_status", required=True)})

    def education(self, value: object, path: str) -> str | None:
        key = token(value) or ""
        return self.code("EDUCATION_LEVEL", "intermediary" if key.startswith("intermediary") else value,
                         path, required=True)

    def income(self, farmer: Farmer, path: str) -> list[str]:
        sources = farmer.livelihood.income_sources or []
        raw = sources.split() if isinstance(sources, str) else list(sources)
        expanded: list[str] = []
        for value in raw:
            expanded += ["crop", "livestock"] if token(value) == "mixed_farming" else [value]
        if not expanded:
            self.report.error(Code.CONTRACT_INVALID, f"{path}.livelihood.income_sources",
                              "at least one is required")
        mapped = (self.code("SOURCE_OF_INCOME", value, f"{path}.livelihood.income_sources")
                  for value in expanded)
        return list(dict.fromkeys(code for code in mapped if code))

    def phones(self, farmer: Farmer, path: str) -> list[dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        for index, phone in enumerate(farmer.contact.phones):
            number = national_phone(phone.number)
            if number is None:
                self.report.warn(Code.CONTRACT_INVALID, f"{path}.contact.phones[{index}]",
                                 "not an Ethiopian mobile number; dropped")
                continue
            rows.setdefault(number, {"phone_number": number,
                                     "phone_type": (token(phone.type) or "other").upper(),
                                     "country_code": "ET", "is_primary": False})
        if not rows:
            self.report.error(Code.CONTRACT_INVALID, f"{path}.contact.phones",
                              "at least one valid mobile number is required")
            return []
        phones = list(rows.values())
        primary = next((row for row in phones if row["phone_type"] == "PRIMARY"), phones[0])
        primary["is_primary"] = True
        return phones

    def kebele(self, farmer: Farmer, inherited: GeoRow | None, path: str) -> GeoRow | None:
        where = farmer.location
        sent = any((where.kebele_code, where.kebele))
        if not sent and inherited:
            return inherited
        row = self.crosswalk.kebele(kebele_code=where.kebele_code, woreda_code=where.woreda_code,
                                    woreda=where.woreda, kebele=where.kebele)
        if row is None:
            self.report.error(Code.LOCATION_UNMAPPED, f"{path}.location",
                              "kebele not found under the woreda sent, by code or by name")
        return row

    def coordinates(self, value: object, path: str, *, required: bool) -> tuple[float, float] | None:
        """(longitude, latitude) from [longitude, latitude] or {"longitude", "latitude"}, in Ethiopia."""
        where = f"{path}.location.coordinates"
        if value is None or value == [] or value == {}:
            if required:
                self.report.error(Code.CONTRACT_INVALID, where,
                                  "is required: [longitude, latitude] of the farm, in decimal degrees")
            return None
        try:
            if isinstance(value, dict):
                longitude, latitude = float(value["longitude"]), float(value["latitude"])
            elif isinstance(value, list) and len(value) >= 2:
                longitude, latitude = float(value[0]), float(value[1])
            else:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            self.report.error(Code.CONTRACT_INVALID, where,
                              "must be [longitude, latitude] in decimal degrees")
            return None
        if in_ethiopia(longitude, latitude):
            return longitude, latitude
        self.report.error(Code.CONTRACT_INVALID, where, (
            "looks like [latitude, longitude]; send [longitude, latitude]" if in_ethiopia(latitude, longitude)
            else "is not in Ethiopia"))
        return None

    @staticmethod
    def location_section(row: GeoRow | None, coordinates: tuple[float, float] | None) -> dict[str, Any]:
        record: dict[str, Any] = {}
        if row:
            levels = (("REGION", row.mds_region_id, row.region_name),
                      ("ZONE", row.mds_zone_id, row.zone_name),
                      ("WOREDA", row.mds_woreda_id, row.woreda_name),
                      ("KEBELE", row.mds_kebele_id, row.kebele_name))
            record["geo_lowest_level_value_id"] = row.mds_kebele_id
            record["geo_code_hierarchy_json"] = json.dumps({"hierarchy": [
                {"level_mnemonic": level, "level_value_id": value, "level_value_mnemonic": name or value}
                for level, value, name in levels]}, ensure_ascii=False)
        if coordinates:
            record.update(longitude=coordinates[0], latitude=coordinates[1])
        return record

    def land(self, land: Land, index: int, geo: GeoRow | None, path: str,
             media: list[MediaSpec]) -> dict[str, Any]:
        where = f"{path}.production.land_information[{index}]"
        land_id = clean(land.land_id)
        ownership = self.code("LAND_OWNERSHIP_TYPE", land.ownership_type or "owner",
                              f"{where}.ownership_type")
        owned = (ownership or "").upper() == "OWNER"
        if land_id is None and owned:
            self.report.error(Code.CONTRACT_INVALID, f"{where}.land_id", "is required for owned land")
        if land_id and len(land_id) > MAX_LAND_ID:
            self.report.error(Code.CONTRACT_INVALID, f"{where}.land_id",
                              f"must be at most {MAX_LAND_ID} characters")
        area = land.total_land_area
        if area is None or area < MIN_LAND_HECTARES:
            self.report.error(Code.CONTRACT_INVALID, f"{where}.total_land_area",
                              f"must be at least {MIN_LAND_HECTARES} hectares")
        kebele = woreda_id = None
        if land.kebele_code or land.kebele:
            row = self.crosswalk.kebele(kebele_code=land.kebele_code, kebele=land.kebele)
            kebele = row.kebele_name if row else clean(land.kebele) or clean(land.other_kebele)
            woreda_id = row.mds_woreda_id if row else None
            if row and geo and row.mds_woreda_id != geo.mds_woreda_id:
                self.report.error(Code.LOCATION_UNMAPPED, where,
                                  "the kebele does not belong to the farmer's woreda")
        if owned and not (land.kebele_code or land.kebele):
            self.report.error(Code.CONTRACT_INVALID, where, "owned land must include a kebele")
        ref = f"land-{index + 1}"
        spec = media_spec(land.land_certificate_image, f"certificate-{ref}", "land_certificate")
        if owned:
            # The image itself: `certificate: true` alone is not a certificate.
            if spec is None:
                self.report.error(Code.CONTRACT_INVALID, f"{where}.land_certificate_image",
                                  "owned land must include a land certificate image: an https URL, "
                                  "or {\"filename\", \"data_base64\"}")
            else:
                spec = replace(spec, required=True)
        row_out = compact({"land_ref": ref, "land_id": land_id, "land_ownership_type": ownership,
                           "land_size": area, "unit": "HECTARE",
                           "land_kebele": (kebele or (geo.kebele_name if geo else None) or "")[:100],
                           "__woreda_id": woreda_id})
        if spec:
            media.append(spec)
            row_out["certificate_storage_id"] = {"__media_ref": spec.ref}
        return row_out

    def children(self, farmer: Farmer, lands: list[dict[str, Any]], path: str) -> dict[str, list[Any]]:
        """Crops, livestock and inputs are farmer-level in Pula; OAN hangs them on a land (Q6)."""
        production = farmer.production
        out: dict[str, list[Any]] = {"crops": [], "livestock": [], "inputs": []}
        machinery, finance, inputs = production.machinery, production.finance, production.inputs
        waters = self.codes("WATER_SOURCE", production.crop_water_sources,
                            f"{path}.production.crop_water_sources")
        animal_waters = self.codes("WATER_SOURCE", production.livestock_water_sources,
                                   f"{path}.production.livestock_water_sources")
        has_inputs = any((inputs, machinery, finance, waters, animal_waters))
        has_children = bool(production.crop_information or production.livestock_information or has_inputs)
        if not lands:
            if has_children and self.settings.no_land_policy == "reject":
                self.report.error(Code.CONTRACT_INVALID, f"{path}.production.land_information",
                                  "crops, livestock and inputs need a land to attach to")
            elif has_children:
                self.report.warn(Code.CONTRACT_INVALID, f"{path}.production",
                                 "no land: crops, livestock and inputs were dropped")
            return out
        link = lands[0]["land_ref"]
        if has_children and len(lands) > 1:
            self.report.warn(Code.CONTRACT_INVALID, f"{path}.production",
                             "several lands: crops, livestock and inputs attached to the first")
        crops: dict[str, dict[str, Any]] = {}
        for index, crop in enumerate(production.crop_information):
            where = f"{path}.production.crop_information[{index}].crop_code"
            commodity = self.code("CROP_COMMODITY", crop.crop_code, where, required=True)
            planted = parse_date(crop.crop_date)
            if commodity:
                crops.setdefault(commodity, compact({
                    "link_land_ref": link, "commodity": commodity, "end_use": "FOOD_HUMAN_CONSUMPTION",
                    "planted_date": planted.isoformat() if planted else None}))
        animals: dict[str, dict[str, Any]] = {}
        for index, animal in enumerate(production.livestock_information):
            where = f"{path}.production.livestock_information[{index}].livestock_code"
            kind = self.code("LIVESTOCK_TYPE", animal.livestock_code, where, required=True)
            if kind:
                row = animals.setdefault(kind, {"link_land_ref": link, "livestock_type": kind,
                                                "head_count": 0})
                row["head_count"] += animal.count or 0
        out["crops"], out["livestock"] = list(crops.values()), list(animals.values())
        if has_inputs:
            types = self.machinery(machinery.types if machinery else None, path)
            sources = self.codes("FINANCE_ACCESS", finance.sources if finance else None,
                                 f"{path}.production.finance.sources")
            out["inputs"] = [compact({
                "link_land_ref": link,
                "fertilizer_use": to_bool(inputs.uses_fertilizer) if inputs else None,
                "pesticide_use": to_bool(inputs.uses_pesticide) if inputs else None,
                "insecticide_use": to_bool(inputs.uses_insecticide) if inputs else None,
                "improved_seed_use": to_bool(inputs.uses_improved_seed) if inputs else None,
                "access_to_machinery": to_bool(machinery.has_access) if machinery else None,
                "machinery_types": types or None, "machinery_type": single(types),
                "access_to_finance": to_bool(finance.has_access) if finance else None,
                "finance_access_types": sources or None, "finance_access_type": single(sources),
                "water_sources": waters or None, "water_source": single(waters),
                "livestock_water_sources": animal_waters or None,
                "livestock_water_source": single(animal_waters)})]
        return out

    def codes(self, attribute: str, values: list[str] | None, path: str) -> list[str]:
        mapped = (self.code(attribute, value, path) for value in values or [])
        return list(dict.fromkeys(code for code in mapped if code))

    def machinery(self, values: list[str] | None, path: str) -> list[str]:
        """Some machinery codes are not in MDS yet: drop those and warn, per the plan."""
        kept = []
        for value in values or []:
            code = self.crosswalk.code("FARM_MACHINERY", value)
            if code is None:
                self.report.warn(Code.CODE_UNMAPPED, f"{path}.production.machinery.types",
                                 f"{value!r} has no mapping; dropped")
            else:
                kept.append(code)
        return list(dict.fromkeys(kept))

    def membership(self, farmer: Farmer, path: str) -> dict[str, Any]:
        memberships = farmer.memberships
        cooperative, union, cluster = (memberships.primary_cooperative, memberships.cooperative_union,
                                       memberships.farmer_cluster)
        return compact({
            "is_primary_cooperative_member": to_bool(cooperative.is_member) if cooperative else None,
            "primary_cooperative_name": (cooperative.other_name or cooperative.code) if cooperative else None,
            "is_cooperative_union_member": to_bool(union.is_member) if union else None,
            "cooperative_union_name": (union.other_name or union.code) if union else None,
            "is_farmer_cluster_member": to_bool(cluster.is_member) if cluster else None,
            "farmer_cluster_role": (token(cluster.role) or "").upper() or None if cluster else None,
            "primary_commodity": self.code("CROP_COMMODITY", cluster.primary_commodity,
                                           f"{path}.memberships.farmer_cluster.primary_commodity")
            if cluster else None})

    def sections(self, farmer: Farmer, record: FarmerRecord, *, pula_id: str, is_head: bool, path: str,
                 language_code: str | None, geo: GeoRow | None, coordinates: tuple[float, float] | None,
                 media: list[MediaSpec]) -> tuple[dict[str, list[Any]], dict[str, Any]]:
        out: dict[str, list[Any]] = {key: [] for key in SECTIONS}
        submission = record.submission
        submitted = parse_date(submission.submitted_at)
        if submitted is None:
            self.report.error(Code.CONTRACT_INVALID, "submission.submitted_at", "must be an ISO date")
        if clean(submission.enumerator.name) is None:
            self.report.error(Code.CONTRACT_INVALID, "submission.enumerator.name", "is required")
        identity = self.national_id(farmer, path)
        name = self.names(farmer, language_code, path)
        personal = self.demographics(farmer, path)
        farming = self.code("FARMING_TYPE", farmer.livelihood.farming_type,
                            f"{path}.livelihood.farming_type", required=True)
        income = self.income(farmer, path)

        out["farmer_household_lookup"] = [{"is_household_head": is_head}]
        out["farmer_identity"] = [compact({
            # Pula does not send it: agreed that a farmer it sends has consented.
            **identity, "consent_form": True, "pula_id": pula_id, "import_source": "PULA",
            "enumerator_name": clean(submission.enumerator.name),
            "enumerator_user_id": clean(submission.enumerator.external_id),
            "data_collection_date": submitted.isoformat() if submitted else None})]
        email = (clean(farmer.contact.email) or "").lower() or None
        if email and not valid_email(email):
            # Optional, so a bad one is left out, as the registry does for its sources.
            self.report.warn(Code.CONTRACT_INVALID, f"{path}.contact.email", "not a valid address; dropped")
            email = None
        # The names live in the personal details section on develop.
        out["farmer_personal_details"] = [compact({
            **name, **personal, "farming_type": farming,
            "education_level": self.education(farmer.demographics.education,
                                              f"{path}.demographics.education"),
            "has_personal_phone": to_bool(farmer.contact.has_personal_phone),
            "email": email, "emails": [{"address": email, "is_primary": True}] if email else None})]
        out["farmer_photo"] = [{}]
        out["farmer_phones"] = self.phones(farmer, path)
        out["farmer_socio_economic_health"] = [compact({
            # Everyone Pula sends as a farmer (the head and each additional farmer) is one; the
            # registry keeps the flag on this section. Other household members are not sent as farmers.
            "is_farmer": True,
            "income_sources": income or None, "source_of_income": single(income),
            "source_of_income_other": clean(farmer.livelihood.other_income_source),
            "is_psnp_user": self.required_bool(farmer.demographics.is_psnp_user,
                                               f"{path}.demographics.is_psnp_user"),
            "disabled": to_bool(farmer.demographics.is_disabled)})]
        out["farmer_location"] = [self.location_section(geo, coordinates)]
        lands = [self.land(land, index, geo, path, media)
                 for index, land in enumerate(farmer.production.land_information)]
        children = self.children(farmer, lands, path)
        out["farmer_lands"] = lands
        out["farmer_crops_intake"] = children["crops"]
        out["farmer_livestock_intake"] = children["livestock"]
        out["farmer_farm_inputs_intake"] = children["inputs"]
        out["farmer_membership"] = [self.membership(farmer, path)]
        out["farmer_documents"] = [{}]
        return out, {**name, **personal}


def single(values: list[str]) -> str | None:
    return values[0] if len(values) == 1 else None


def media_spec(value: object, ref: str, kind: str) -> MediaSpec | None:
    if isinstance(value, dict):
        if value.get("data_base64"):
            return MediaSpec(ref, kind, "base64", str(value["data_base64"]), value.get("filename"))
        value = value.get("url")
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        return MediaSpec(ref, kind, "url", value)
    if isinstance(value, str) and value.startswith("data:") and "," in value:
        return MediaSpec(ref, kind, "base64", value.split(",", 1)[1])
    return None


def additional_pula_id(farmer: AdditionalFarmer) -> str | None:
    """The person's own id from the payload. None is refused: an id is never made up here.

    membership_reference_id is not used: in live payloads it holds the head's reference.
    """
    own = farmer.source_metadata.farm_id if farmer.source_metadata else None
    return clean(own) or clean(farmer.reference_id)


def map_record(record: FarmerRecord, crosswalk: Crosswalk, settings: Settings, today: date) -> MappedRecord:
    report = Report()
    mapper = FarmerMapper(crosswalk, settings, report, today)
    farm_id = clean(record.source_metadata.farm_id)
    if farm_id is None:
        report.error(Code.CONTRACT_INVALID, "source_metadata.farm_id", "is required")
        return MappedRecord(report)
    if len(farm_id) > MAX_PULA_ID:
        report.error(Code.ID_INVALID, "source_metadata.farm_id", f"must be at most {MAX_PULA_ID} characters")
    is_head = to_bool(record.household.is_household_head)
    if is_head is None:
        report.error(Code.CONTRACT_INVALID, "household.is_household_head", "must be true or false")
        return MappedRecord(report)

    language = record.farmer.location.primary_language_code
    geo = mapper.kebele(record.farmer, None, "farmer")
    gps = mapper.coordinates(record.farmer.location.coordinates, "farmer",
                             required=settings.require_coordinates)
    head_media: list[MediaSpec] = []
    sections, head = mapper.sections(record.farmer, record, pula_id=farm_id, is_head=is_head, path="farmer",
                                     language_code=language, geo=geo,
                                     coordinates=gps, media=head_media)
    photo = next((image for image in record.survey_images
                  if isinstance(image, dict) and image.get("label") == "farmer_photo"), None)
    spec = media_spec(photo, "farmer-photo", "farmer_photo")
    if spec:
        head_media.append(spec)
        sections["farmer_photo"] = [{"record_image_document_id": {"__media_ref": spec.ref}}]
    head_pula_id: str | None = None
    if is_head:
        sections.update(household_sections(record, head, mapper))
    else:
        head_pula_id = clean(record.household.registration_links.member_reference_id)
        if head_pula_id is None:
            report.error(Code.CONTRACT_INVALID, "household.registration_links.member_reference_id",
                         "the head's id is required for a farmer who is not the head")
        if record.additional_farmers or record.other_household_members:
            report.warn(Code.CONTRACT_INVALID, "additional_farmers",
                        "used only when the farmer is the household head; ignored")

    identity = sections["farmer_identity"][0]
    farmers = [MappedFarmer(farm_id, "head" if is_head else "member_of_household", 0, head_pula_id,
                            identity.get("foundational_id"),
                            envelope(sections, farm_id, head_pula_id, record), head_media,
                            clean(record.farmer.reference_id))]
    if is_head:
        for index, extra in enumerate(record.additional_farmers):
            path = f"additional_farmers[{index}]"
            pula_id = additional_pula_id(extra)
            if pula_id is None:
                report.error(Code.ID_INVALID, f"{path}.source_metadata.farm_id",
                             "an additional farmer needs its own farm_id or reference_id")
                continue
            if len(pula_id) > MAX_PULA_ID:
                report.error(Code.ID_INVALID, path, f"its id must be at most {MAX_PULA_ID} characters")
            media: list[MediaSpec] = []
            extra_sections, _ = mapper.sections(
                extra, record, pula_id=pula_id, is_head=False, path=path,
                language_code=extra.location.primary_language_code or language,
                geo=mapper.kebele(extra, geo, path),
                coordinates=mapper.coordinates(extra.location.coordinates, path, required=False) or gps,
                media=media)
            farmers.append(MappedFarmer(
                pula_id, "additional_farmer", index + 1, farm_id,
                extra_sections["farmer_identity"][0].get("foundational_id"),
                envelope(extra_sections, pula_id, farm_id, record), media, clean(extra.reference_id)))

    for farmer in farmers:
        use_registry_codes(farmer.payload["sections"], crosswalk.lists, report, farmer.pula_id)
    seen: dict[str, str] = {}
    for farmer in farmers:
        fin = farmer.foundational_id
        if fin and seen.setdefault(fin, farmer.pula_id) != farmer.pula_id:
            report.error(Code.ID_DUPLICATE, farmer.pula_id, "shares a national ID with another farmer")
    ids = [farmer.pula_id for farmer in farmers]
    if len(set(ids)) != len(ids):
        report.error(Code.ID_DUPLICATE, "additional_farmers", "two farmers have the same id")
    return MappedRecord(report, [] if report.issues else farmers)


def envelope(sections: dict[str, list[Any]], pula_id: str, head_pula_id: str | None,
             record: FarmerRecord) -> dict[str, Any]:
    return compact({"schema_version": 1, "pula_id": pula_id, "head_pula_id": head_pula_id,
                    "actor": clean(record.submission.enumerator.name), "sections": sections})


def map_land_update(record: LandUpdateRecord, crosswalk: Crosswalk, settings: Settings,
                    today: date) -> MappedRecord:
    """Lands for a farmer already in the register; the writer checks the kebele's woreda."""
    report = Report()
    mapper = FarmerMapper(crosswalk, settings, report, today)
    farmer = Farmer(national_id=record.national_id)
    identity = mapper.national_id(farmer, "record")
    media: list[MediaSpec] = []
    lands = [mapper.land(land, index, None, "record", media)
             for index, land in enumerate(record.land_information)]
    farm_id = clean(record.farm_id) or ""
    use_registry_codes({"farmer_lands": lands}, crosswalk.lists, report, farm_id)
    if report.issues:
        return MappedRecord(report)
    payload = {"schema_version": 1, "pula_id": farm_id, "national_id": identity,
               "sections": {"farmer_lands": lands}}
    return MappedRecord(report, [MappedFarmer(farm_id, "land_update", 0, None,
                                              identity.get("foundational_id"), payload, media)])
