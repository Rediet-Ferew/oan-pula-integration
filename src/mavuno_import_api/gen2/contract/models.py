"""The Pula payload, version 1: the public contract kept from `pula-import_api`.

Only the shape is enforced here; values are checked by `mapping`, which reports
every problem of a record at once. Unknown fields are accepted and ignored, as
Pula's senders include fields the registry has no use for. Real traffic mixes
`*_code` and name fields for locations, so both are read.
"""
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Loose(BaseModel):
    model_config = ConfigDict(extra="ignore")


class NationalId(Loose):
    type: str | None = None
    value: str | int | None = None


class NameParts(Loose):
    given: str | None = None
    family: str | None = None
    grandfather: str | None = None
    full_name: str | None = None


class Names(BaseModel):
    """`other` is the local name; senders also use a block named after the language."""

    model_config = ConfigDict(extra="allow")

    english: NameParts = Field(default_factory=NameParts)
    amharic: NameParts | None = None
    other: NameParts | None = None

    def local(self) -> NameParts | None:
        if self.other and any((self.other.given, self.other.family, self.other.grandfather)):
            return self.other
        for value in (self.model_extra or {}).values():
            if isinstance(value, dict):
                return NameParts.model_validate(value)
        return None


class Demographics(Loose):
    gender: str | None = None
    birthdate: str | None = None
    age: int | str | None = None
    is_disabled: bool | str | None = None
    marital_status: str | None = None
    education: str | None = None
    is_psnp_user: bool | str | None = None


class Phone(Loose):
    number: str | int | None = None
    type: str | None = None


class Contact(Loose):
    has_personal_phone: bool | str | None = None
    phones: list[Phone] = Field(default_factory=list)
    email: str | None = None


class Location(Loose):
    region_code: str | int | None = None
    zone_code: str | int | None = None
    woreda_code: str | int | None = None
    kebele_code: str | int | None = None
    region: str | None = None
    zone: str | None = None
    woreda: str | None = None
    kebele: str | None = None
    other_woreda: str | None = None
    other_kebele: str | None = None
    primary_language_code: str | None = None
    coordinates: list[Any] | dict[str, Any] | None = None  # checked in mapping, with a clear message


class Livelihood(Loose):
    farming_type: str | None = None
    income_sources: list[str] | str | None = None
    other_income_source: str | None = None


class Land(Loose):
    land_id: str | int | None = None
    ownership_type: str | None = None
    total_land_area: float | None = None
    kebele_code: str | int | None = None
    kebele: str | None = None
    other_kebele: str | None = None
    certificate: bool | None = None
    narlais_match: bool | None = None
    land_certificate_image: str | dict[str, Any] | None = None


class Crop(Loose):
    crop_code: str | None = None
    crop_date: str | None = None


class Livestock(Loose):
    livestock_code: str | None = None
    count: int | None = None


class Inputs(Loose):
    uses_fertilizer: bool | str | None = None
    uses_pesticide: bool | str | None = None
    uses_insecticide: bool | str | None = None
    uses_improved_seed: bool | str | None = None


class Access(Loose):
    has_access: bool | str | None = None
    types: list[str] | None = None
    sources: list[str] | None = None


class Production(Loose):
    land_information: list[Land] = Field(default_factory=list)
    crop_information: list[Crop] = Field(default_factory=list)
    livestock_information: list[Livestock] = Field(default_factory=list)
    crop_water_sources: list[str] | None = None
    livestock_water_sources: list[str] | None = None
    inputs: Inputs | None = None
    machinery: Access | None = None
    finance: Access | None = None


class Membership(Loose):
    is_member: bool | str | None = None
    code: str | None = None
    other_name: str | None = None
    primary_commodity: str | None = None
    role: str | None = None


class Memberships(Loose):
    primary_cooperative: Membership | None = None
    cooperative_union: Membership | None = None
    farmer_cluster: Membership | None = None


class SourceMetadata(Loose):
    farm_id: str | None = None


class Farmer(Loose):
    reference_id: str | None = None
    national_id: NationalId | None = None
    names: Names = Field(default_factory=Names)
    demographics: Demographics = Field(default_factory=Demographics)
    contact: Contact = Field(default_factory=Contact)
    location: Location = Field(default_factory=Location)
    livelihood: Livelihood = Field(default_factory=Livelihood)
    production: Production = Field(default_factory=Production)
    memberships: Memberships = Field(default_factory=Memberships)


class AdditionalFarmer(Farmer):
    relationship_to_head: str | None = None
    membership_reference_id: str | None = None
    source_metadata: SourceMetadata | None = None


class MemberNames(Loose):
    english_full_name: str | None = None
    amharic_full_name: str | None = None
    other_full_name: str | None = None


class HouseholdMember(Loose):
    membership_reference_id: str | None = None
    reference_id: str | None = None
    relationship_to_head: str | None = None
    gender: str | None = None
    birthdate: str | None = None  # Ethiopian calendar, unlike every other date
    names: MemberNames = Field(default_factory=MemberNames)
    is_farmer: bool | str | None = None


class Enumerator(Loose):
    name: str | None = None
    external_id: str | None = None


class SubmissionInfo(Loose):
    submitted_at: str | None = None
    enumerator: Enumerator = Field(default_factory=Enumerator)


class RegistrationLinks(Loose):
    member_reference_id: str | None = None


class HouseholdSummary(Loose):
    size_of_family: int | None = None
    number_of_children: int | None = None
    number_of_males: int | None = None
    number_of_females: int | None = None


class Household(Loose):
    is_household_head: bool | str | None = None
    registration_links: RegistrationLinks = Field(default_factory=RegistrationLinks)
    summary: HouseholdSummary = Field(default_factory=HouseholdSummary)


class FarmerRecord(Loose):
    source_metadata: SourceMetadata = Field(default_factory=SourceMetadata)
    submission: SubmissionInfo = Field(default_factory=SubmissionInfo)
    household: Household = Field(default_factory=Household)
    farmer: Farmer
    additional_farmers: list[AdditionalFarmer] = Field(default_factory=list)
    other_household_members: list[HouseholdMember] = Field(default_factory=list)
    survey_images: list[Any] = Field(default_factory=list)


class BatchRecord(Loose):
    record_id: str | None = None
    payload: dict[str, Any]


class BatchRequest(Loose):
    batch_reference: str | None = None
    import_xmlid: str | None = None
    chunk_size: int = Field(default=10, ge=1, le=10)
    stop_on_error: bool = False
    records: list[BatchRecord] = Field(min_length=1, max_length=10)

    @model_validator(mode="before")
    @classmethod
    def unwrap_template(cls, data: Any) -> Any:
        if isinstance(data, dict) and "records" not in data and isinstance(
                data.get("batch_request_template"), dict):
            return data["batch_request_template"]
        return data


class LandUpdateRecord(Loose):
    record_id: str
    farm_id: str
    national_id: NationalId
    land_information: list[Land] = Field(min_length=1)

    @model_validator(mode="after")
    def require_land_ids(self) -> "LandUpdateRecord":
        for index, land in enumerate(self.land_information):
            if land.land_id in (None, ""):
                raise ValueError(f"land_information[{index}] must include land_id.")
        return self


class LandUpdateRequest(Loose):
    batch_reference: str | None = None
    chunk_size: int = Field(default=10, ge=1, le=10)
    stop_on_error: bool = False
    records: list[LandUpdateRecord] = Field(min_length=1, max_length=10)


class RecordResult(BaseModel):
    index: int
    record_id: str | None = None
    status: str  # queued | rejected
    intake_id: int | None = None
    duplicate: bool = False
    reason: str | None = None
    error: str | None = None
    errors: list[dict[str, str]] = Field(default_factory=list)
    warnings: list[dict[str, str]] = Field(default_factory=list)
    submission_ids: list[int] = Field(default_factory=list, exclude=True)


class ChunkResult(BaseModel):
    chunk_index: int
    requested: int
    processed: int
    succeeded: int = 0
    skipped: int = 0
    queued: int
    failed: int
    results: list[RecordResult]


class BatchResponse(BaseModel):
    source: str = "mavuno"
    batch_reference: str | None = None
    import_xmlid: str = "oan-farmer-intake-form"
    storage_table: str = "pula_gen2.intake"
    total_records: int
    chunk_size: int
    chunk_count: int
    processed: int
    succeeded: int = 0
    skipped: int = 0
    queued: int
    failed: int
    chunks: list[ChunkResult]
