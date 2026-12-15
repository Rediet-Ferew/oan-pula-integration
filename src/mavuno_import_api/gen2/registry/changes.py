"""A farmer's update, as Partner API messages: one per section that changes.

The registry takes one section of one farmer per message (farmer-registry pula_ingest.py,
docs/pula-intake.md) and matches each row to the farmer's records itself: a registered farmer's
section becomes one change request, a farmer still on a draft or pending form has the section
written on the form. Here only what differs from the register (or the form) is worked out, so an
update that changes nothing sends nothing. An empty value never clears a field, and a section's
screen decides which fields it may change.

A phone row names its record by phone_number and a land row by land_id, and carries only the
fields that change; a new row carries all of its fields. The registry takes no update to
membership, crops, livestock, farm inputs or the household: a change there is reported as left out.
"""
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from .records import HOUSEHOLD_REGISTER, resolved
from .register import Register, Section, WriteRefused, reference_woreda
from ..config import Settings
from ..errors import Code

# The mapped sections merged into the farmer's own record.
FARMER_SECTIONS = ("farmer_household_lookup", "farmer_identity", "farmer_personal_details", "farmer_photo",
                   "farmer_socio_economic_health", "farmer_location", "farmer_documents")
# The farmer's own sections the registry lets an update change (pula_ingest.py), in the order
# that takes a field shown on several.
OWN_SECTIONS = ("farmer_identity", "farmer_personal_details", "farmer_location", "farmer_socio_economic_health",
                "farmer_email", "farmer_documents", "farmer_photo")
# Every section the registry takes an update to.
REGISTRY_TAKES = frozenset({*OWN_SECTIONS, "farmer_phones", "farmer_lands"})
# Never set by an update: the registry refuses a section naming any (its PROTECTED), and what
# identifies the farmer's place in the register stays as it was.
FIXED_FIELDS = frozenset({
    "internal_record_id", "link_internal_record_id", "functional_record_id", "submission_id",
    "application_reference", "record_status", "record_name", "search_text", "created_by", "created_at",
    "last_approved_at", "last_approved_by", "pula_id", "import_source", "oan_documents",
    "matched_household_id", "is_household_head"})
# The registry works these out from the household's members.
COUNTED_FIELDS = frozenset({"size_of_group", "number_of_male_members", "number_of_female_members",
                            "household_head"})
MEMBERS_SECTION = "household_household_household_member_section_02"
MEMBER_NAMES = ("first_name", "middle_name", "last_name")
# Mapped section -> the message's section, register table, the fields naming its record (none: one record).
CHILDREN = (("farmer_crops_intake", "farmer_crops", "crops", ("commodity",)),
            ("farmer_farm_inputs_intake", "farmer_farm_inputs", "farm_inputs", None),
            ("farmer_livestock_intake", "farmer_livestock", "livestocks", ("livestock_type",)))


@dataclass(frozen=True)
class Change:
    """One section's message: its name (the registry's section mnemonic) and its rows."""

    section: str
    rows: list[dict[str, Any]]


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    # Fields no screen lets an update set.
    left_out: set[str] = field(default_factory=set)


def _json(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in "[{":
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def same(stored: Any, sent: Any) -> bool:
    if isinstance(stored, (date, datetime)):
        return stored.isoformat()[:10] == str(sent)[:10]
    if isinstance(stored, (int, float, Decimal)) and not isinstance(stored, bool):
        try:
            return abs(float(stored) - float(sent)) < 1e-9
        except (TypeError, ValueError):
            return False
    return bool(_json(stored) == _json(sent))


def differences(stored: dict[str, Any], sent: dict[str, Any]) -> dict[str, Any]:
    """What `sent` would change. Nothing empty counts."""
    return {key: value for key, value in sent.items()
            if value not in (None, "", [], {}) and not (key in stored and same(stored[key], value))}


class Planner:
    """What differs from the farmer's records, in the register or, with `form`, on that form."""

    def __init__(self, register: Register, settings: Settings, documents: dict[str, Any],
                 form: str | None = None):
        self.register, self.settings, self.documents, self.form = register, settings, documents, form
        self.plan = Plan()
        self.screens = register.sections(settings.farmer_register_id)

    def _children(self, table: str, link: str) -> list[dict[str, Any]]:
        return self.register.children(table, link, self.form)

    def _allowed(self, section: Section, row: dict[str, Any]) -> dict[str, Any]:
        kept = {key: value for key, value in row.items() if key in section.fields and key not in FIXED_FIELDS}
        self.plan.left_out |= {f"{section.section_id}.{key}" for key in set(row) - set(kept)}
        return kept

    def _section(self, section_id: str, screens: dict[str, Section] | None = None) -> Section:
        section = (self.screens if screens is None else screens).get(section_id)
        if section is None:
            raise WriteRefused(Code.REGISTRY_REJECTED,
                               f"the registry shows no section {section_id} to change")
        return section

    def _add(self, name: str, rows: list[dict[str, Any] | None]) -> None:
        if not (kept := [row for row in rows if row]):
            return
        if name not in REGISTRY_TAKES:
            self.plan.left_out.add(f"{name} (the registry takes no update to it)")
            return
        self.plan.changes.append(Change(name, kept))

    def _row(self, section: Section, current: dict[str, Any] | None, sent: dict[str, Any],
             key: tuple[str, ...] = ()) -> dict[str, Any] | None:
        """A row to add, or what changes in the record its key names; None when nothing does."""
        if current is None:
            return self._allowed(section, sent) or None
        changed = self._allowed(section, differences(current, sent))
        if not changed:
            return None
        return {**{name: sent[name] for name in key if sent.get(name) not in (None, "")}, **changed}

    # The farmer

    def farmer(self, existing: dict[str, Any], sections: dict[str, list[dict[str, Any]]]) -> None:
        sent: dict[str, Any] = {}
        for name in FARMER_SECTIONS:
            for row in sections.get(name) or []:
                sent.update(resolved(row, self.documents))
        changed = differences(existing, sent)
        self.plan.left_out |= {key for key in changed if key in FIXED_FIELDS}
        changed = {key: value for key, value in changed.items() if key not in FIXED_FIELDS}
        for name in OWN_SECTIONS:
            section = self.screens.get(name)
            if section is None or section.section_register_id != self.settings.farmer_register_id:
                continue
            fields = {key: changed.pop(key) for key in list(changed) if key in section.fields}
            self._add(name, [fields])
        self.plan.left_out |= set(changed)

    def phones(self, farmer_id: str, sent: list[dict[str, Any]]) -> None:
        section, rows = self._section("farmer_phones"), []
        current = self._children("farmer_phones", farmer_id)
        primary = next((phone["phone_number"] for phone in sent if phone.get("is_primary")), None)
        for phone in sent:
            match = next((row for row in current if row["phone_number"] == phone["phone_number"]), None)
            rows.append(self._row(section, match, phone, ("phone_number",)))
        numbers = {phone["phone_number"] for phone in sent}
        if primary:
            rows += [{"phone_number": row["phone_number"], "is_primary": False}
                     for row in current if row.get("is_primary") and row["phone_number"] not in numbers]
        self._add("farmer_phones", rows)

    def membership(self, farmer_id: str, sent: list[dict[str, Any]]) -> None:
        wanted = next((row for row in sent if row), None)
        if not wanted:
            return
        section = self.screens.get("farmer_membership")
        if section is None:
            return
        current = self._children("membership_details", farmer_id)
        self._add("farmer_membership", [self._row(section, current[0] if current else None, wanted)])

    # Lands, and what the farmer grows and keeps

    def lands(self, farmer_id: str, sent: list[dict[str, Any]]) -> None:
        if not sent:
            return
        section, rows = self._section("farmer_lands"), []
        current = self._children("lands", farmer_id)
        for source in sent:
            land = resolved(source, self.documents)
            land.pop("land_ref", None)
            match = next((row for row in current if land.get("land_id") and row.get("land_id") == land["land_id"]),
                         None)
            if match is None and not land.get("land_id"):
                # Without an id, the same land sent again is recognised by what it says.
                match = next((row for row in current if not row.get("land_id")
                              and row.get("land_ownership_type") == land.get("land_ownership_type")
                              and same(row.get("land_size") or 0, land.get("land_size") or 0)), None)
            row = self._row(section, match, land, ("land_id",))
            if row and match is not None and not land.get("land_id"):
                # The registry names a land by its land_id: one without cannot be changed, only added.
                self.plan.left_out.add("farmer_lands: a land without land_id")
                continue
            rows.append(row)
        self._add("farmer_lands", rows)

    def children(self, farmer_id: str, sections: dict[str, list[dict[str, Any]]]) -> None:
        """Crops, farm inputs and livestock: the farmer's, whatever land Pula put them on."""
        for name, section_id, table, key in CHILDREN:
            sent, section = sections.get(name) or [], self.screens.get(section_id)
            if not sent or section is None:
                continue
            current = self._children(table, farmer_id)
            rows = []
            for source in sent[:1] if key is None else sent:  # a section without a key is one record
                child = resolved(source, self.documents)
                child.pop("link_land_ref", None)
                match = next((row for row in current if key is None or all(
                    str(row.get(part) or "") == str(child.get(part) or "") for part in key)), None)
                rows.append(self._row(section, match, child, key or ()))
            self._add(section_id, rows)

    # The household

    def household(self, household_id: str, sections: dict[str, list[dict[str, Any]]]) -> None:
        information = sections.get("household_information") or []
        members = sections.get("hh_members") or []
        if not information and not members:
            return
        stored = self.register.record("households", household_id, self.form)
        if self.form and stored is None:
            return  # a member's household is changed through its head
        screens = self.register.sections(HOUSEHOLD_REGISTER)
        section = screens.get("household_information")
        if stored and information and section:
            self._add("household_information", [self._allowed(section, differences(stored, {
                key: value for key, value in information[0].items() if key not in COUNTED_FIELDS}))])
        section = screens.get(MEMBERS_SECTION)
        if section is None or not members:
            return
        current = self._children("household_members", household_id)

        def name(row: dict[str, Any]) -> tuple[str, ...]:
            return tuple(str(row.get(key) or "").strip().casefold() for key in MEMBER_NAMES)

        self._add("hh_members", [self._row(section, next((row for row in current if name(row) == name(member)),
                                                          None), member, MEMBER_NAMES) for member in members])


def plan_update(register: Register, settings: Settings, *, existing: dict[str, Any], payload: dict[str, Any],
                documents: dict[str, Any], form: str | None = None) -> Plan:
    """Every section a farmer's update changes; `form`: the farmer is on that form, not registered."""
    sections: dict[str, list[dict[str, Any]]] = payload["sections"]
    farmer_id = str(existing["internal_record_id"])
    planner = Planner(register, settings, documents, form)
    if "farmer_identity" in sections:
        planner.farmer(existing, sections)
        planner.phones(farmer_id, sections.get("farmer_phones") or [])
        planner.membership(farmer_id, sections.get("farmer_membership") or [])
        if existing.get("link_internal_record_id"):
            planner.household(str(existing["link_internal_record_id"]), sections)
    planner.lands(farmer_id, sections.get("farmer_lands") or [])
    planner.children(farmer_id, sections)
    return planner.plan


def check_land_woredas(existing: dict[str, Any], lands: list[dict[str, Any]]) -> None:
    woreda = reference_woreda(existing.get("geo_code_hierarchy_json"))
    for land in lands:
        if woreda and land.get("__woreda_id") and land["__woreda_id"] != woreda:
            raise WriteRefused(Code.LOCATION_UNMAPPED,
                               f"land {land.get('land_id')}: the kebele does not belong to the "
                               "farmer's registered woreda")


