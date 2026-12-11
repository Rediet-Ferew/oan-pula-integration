"""A new farmer, as a submission of the registry's Farmer Ingestion Intake form.

The form is filled section by section, as an officer fills it on screen, then finalized,
which sends it for approval. Some rules of the registry shape this:

* A save replaces the rows of that section's register, so every section of the farmer's own
  register must carry the same record id, or each would remove the one before.
* A save is refused while a field its screen requires is empty, and registries differ in
  which screen asks for what. So each of the farmer's own sections carries the whole farmer.
* Nothing in the registry stops the same farmer being submitted twice. The record id is
  therefore worked out from the message, and looked for before the first save, so a retry
  after a crash carries on with the draft it left.
"""
import re
import uuid
from dataclasses import dataclass
from typing import Any

from ..config import Settings
from .staff_api import RegistryRefused, StaffApi

# Stable: the same message always gives the same ids.
RECORD_NAMESPACE = uuid.UUID("6f1c2d0e-6a55-4c8e-9a53-7a3f1f7f7e10")

HOUSEHOLD_REGISTER = "9055ab43-c85d-4833-bd00-ca657bb72644"
MEMBER_REGISTER = "52979fdd-220c-48dd-8de0-0a434e786427"
PHONE_REGISTER = "c4f1d8e2-7a9b-4c5d-8e6f-1a2b3c4d5e6f"
LAND_REGISTER = "493153d5-07ef-4743-8efd-07f4099772b9"
CROP_REGISTER = "5fa096f8-ffdc-4b0a-ab16-9ca386c23310"
INPUT_REGISTER = "18df8370-3e9a-493f-aa27-fc1b9e05629c"
LIVESTOCK_REGISTER = "4bcb88a3-fc5e-44d2-abc6-e2c68670c5bb"
MEMBERSHIP_REGISTER = "495f251c-83a5-4025-a307-1925712c9d0b"
# How the registry words a required answer that is missing, on one section and on a whole form:
# "Membership: Member of a farmer cluster is required. Open Membership, fill it in and save, ..."
_MISSING = re.compile(r"^.+: .+ is required\. (Open .+ then submit again|.+ before pressing Next)\.$",
                      re.DOTALL)
LAND_CHILDREN = ("farmer_crops_intake", "farmer_farm_inputs_intake", "farmer_livestock_intake")
ID_KEYS = ("internal_record_id", "link_internal_record_id")


@dataclass(frozen=True)
class FormSection:
    name: str  # as the mapping names it
    section_id: str
    register_id: str | None = None  # None: the farmer's own register


# In the order the form shows them: a land is saved before what grows on it.
FORM_SECTIONS = (
    FormSection("farmer_household_lookup", "farmer_household_lookup"),
    FormSection("farmer_identity", "farmer_identity"),
    FormSection("farmer_personal_details", "farmer_personal_details"),
    FormSection("farmer_photo", "farmer_photo"),
    FormSection("farmer_phones", "farmer_phones", PHONE_REGISTER),
    FormSection("farmer_socio_economic_health", "farmer_socio_economic_health"),
    FormSection("household_information", "household_information", HOUSEHOLD_REGISTER),
    FormSection("hh_members", "household_household_household_member_section_02", MEMBER_REGISTER),
    FormSection("farmer_location", "farmer_location"),
    FormSection("farmer_lands", "farmer_lands", LAND_REGISTER),
    FormSection("farmer_crops_intake", "farmer_crops_intake", CROP_REGISTER),
    FormSection("farmer_farm_inputs_intake", "farmer_farm_inputs_intake", INPUT_REGISTER),
    FormSection("farmer_livestock_intake", "farmer_livestock_intake", LIVESTOCK_REGISTER),
    FormSection("farmer_membership", "farmer_membership", MEMBERSHIP_REGISTER),
)


def only_missing(message: str) -> bool:
    """Whether the registry refused for nothing but unanswered questions."""
    return all(_MISSING.match(problem.strip()) for problem in message.split("; "))


def record_id(message_id: str, *parts: object) -> str:
    return str(uuid.uuid5(RECORD_NAMESPACE, ":".join([message_id, *map(str, parts)])))


def farmer_record_id(message_id: str) -> str:
    return record_id(message_id)


def resolved(row: dict[str, Any], documents: dict[str, str]) -> dict[str, Any]:
    """A row ready to send: files as document ids, nothing internal left in it."""
    out = {}
    for key, value in row.items():
        if key.startswith("__"):
            continue
        if isinstance(value, dict) and "__media_ref" in value:
            value = documents[value["__media_ref"]]
        out[key] = value
    return out


def form_rows(message_id: str, sections: dict[str, list[dict[str, Any]]], documents: dict[str, str],
              household_id: str | None, *, children_on_land: bool = True) -> dict[str, list[dict[str, Any]]]:
    """Each section's rows, with ids. `household_id` is the head's household, for a member.

    Crops, inputs and livestock hang on a land or on the farmer, depending on the registry's
    version (Register.children_on_land).
    """
    farmer_id = farmer_record_id(message_id)
    land_ids: dict[str, str] = {}
    household = record_id(message_id, "household_information", 0)
    out: dict[str, list[dict[str, Any]]] = {}
    for section in FORM_SECTIONS:
        rows = []
        for index, source in enumerate(sections.get(section.name) or []):
            row = resolved(source, documents)
            reference, link = row.pop("land_ref", None), row.pop("link_land_ref", None)
            if not row:
                continue
            if section.register_id is None:
                row["internal_record_id"] = farmer_id
                if section.name == "farmer_household_lookup" and household_id:
                    row["link_internal_record_id"] = household_id
            else:
                row["internal_record_id"] = record_id(message_id, section.name, index)
                if section.name == "farmer_lands":
                    land_ids[str(reference)] = row["internal_record_id"]
                if section.name in LAND_CHILDREN and children_on_land:
                    row["link_internal_record_id"] = land_ids[str(link)]
                elif section.name == "hh_members":
                    row["link_internal_record_id"] = household
                elif section.name != "household_information":
                    row["link_internal_record_id"] = farmer_id
            rows.append(row)
        if rows:
            out[section.name] = rows
    own = [section.name for section in FORM_SECTIONS if section.register_id is None and section.name in out]
    farmer = {key: value for name in own for key, value in out[name][0].items()}
    out.update({name: [dict(farmer)] for name in own})
    return out


class IntakeForm:
    def __init__(self, api: StaffApi, settings: Settings) -> None:
        self.api, self.settings = api, settings

    def save(self, submission_id: str | None, section: FormSection, rows: list[dict[str, Any]]) -> str:
        answer = self.api.call("/intake-form-data/save_intake_form_submission", {
            "submission_id": submission_id, "section_id": section.section_id, "section_payload": rows,
            "section_register_id": section.register_id or self.settings.farmer_register_id,
            "form_id": self.settings.farmer_intake_form_id,
            "register_id": self.settings.farmer_register_id})
        return str(answer["submission_id"])

    def fill(self, submission_id: str | None, rows: dict[str, list[dict[str, Any]]]) -> str:
        """Save every section. The first save of a new form creates it. Safe to run again."""
        for section in FORM_SECTIONS:
            if rows.get(section.name):
                try:
                    submission_id = self.save(submission_id, section, rows[section.name])
                except RegistryRefused as refused:
                    # One of the farmer's own sections lacks an answer Pula does not collect. What
                    # it does hold travels with the others, and finalizing asks for the rest.
                    if section.register_id is not None or not only_missing(refused.message):
                        raise
        if submission_id is None:
            raise RegistryRefused("EMPTY", "the farmer has no sections")
        return submission_id

    def finalize(self, submission_id: str) -> None:
        """Submit the form for approval."""
        self.api.call("/intake-form-data/finalize_intake_form_submission", {"submission_id": submission_id})

    def discard(self, submission_id: str) -> None:
        """Remove our own draft, so a farmer the registry refused leaves nothing half filled."""
        self.api.call("/intake-form-data/delete_intake_form_submission", {"submission_id": submission_id})
