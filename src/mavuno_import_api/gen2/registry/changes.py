"""A registered farmer's update, as change requests.

One change request covers one section of one record, and the registry allows one undecided
per record and section, so an update becomes several. Only what differs from the register is
sent. An empty value never clears a field, and a section's screen decides which fields it
may change.

What a change request cannot do yet is worked out again later: crops on a land that is
itself still waiting for approval are sent once that land is in the register.
"""
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from .intake_form import HOUSEHOLD_REGISTER, record_id, resolved
from .register import Register, Section, WriteRefused, reference_woreda
from ..config import Settings
from ..errors import Code

# The mapped sections merged into the farmer's own record.
FARMER_SECTIONS = ("farmer_household_lookup", "farmer_identity", "farmer_personal_details", "farmer_photo",
                   "farmer_socio_economic_health", "farmer_location", "farmer_documents")
# Which screen section takes a field shown on several.
PREFERRED = ("farmer_identity", "farmer_personal_details", "farmer_location", "farmer_socio_economic_health",
             "farmer_header", "farmer_email")
# What identifies the farmer's place in the register stays as it was.
FIXED_FIELDS = frozenset({"import_source", "is_household_head", "record_status"})
# The registry works these out from the household's members.
COUNTED_FIELDS = frozenset({"size_of_group", "number_of_male_members", "number_of_female_members",
                            "household_head"})
MEMBERS_SECTION = "household_household_household_member_section_02"
# Mapped section -> screen section, register table, what makes two rows the same one.
CHILDREN = (("farmer_crops_intake", "farmer_crops", "crops", "commodity"),
            ("farmer_farm_inputs_intake", "farmer_farm_inputs", "farm_inputs", None),
            ("farmer_livestock_intake", "farmer_livestock", "livestocks", "livestock_type"))


@dataclass(frozen=True)
class Change:
    """One change request to make."""

    key: str  # the section; each is sent once per update
    register_id: str
    record_id: str
    section: Section
    rows: list[dict[str, Any]]


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    # Something must be approved before the rest can be sent.
    waiting: bool = False
    # Fields no screen lets a change request set.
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
    def __init__(self, register: Register, settings: Settings, message_id: str, documents: dict[str, str]):
        self.register, self.settings = register, settings
        self.message_id, self.documents = message_id, documents
        self.plan = Plan()
        self.screens = register.sections(settings.farmer_register_id)

    def _allowed(self, section: Section, row: dict[str, Any]) -> dict[str, Any]:
        kept = {key: value for key, value in row.items() if key in section.fields}
        self.plan.left_out |= {f"{section.section_id}.{key}" for key in set(row) - set(kept)}
        return kept

    def _section(self, section_id: str) -> Section:
        section = self.screens.get(section_id)
        if section is None:
            raise WriteRefused(Code.REGISTRY_REJECTED,
                               f"the registry shows no section {section_id} to change")
        return section

    def _add(self, section: Section, record: str, rows: list[dict[str, Any]], *,
             register_id: str | None = None) -> None:
        if rows:
            self.plan.changes.append(Change(section.section_id, register_id or self.settings.farmer_register_id,
                                            record, section, rows))

    def _row(self, section: Section, current: dict[str, Any] | None, sent: dict[str, Any], *, link: str,
             new_id: str) -> dict[str, Any] | None:
        """A table row to add, or to change where it differs."""
        if current is None:
            return {**self._allowed(section, sent), "edit_action": "ADD", "internal_record_id": new_id,
                    "link_internal_record_id": link}
        changed = self._allowed(section, differences(current, sent))
        return {**changed, "edit_action": "UPDATE",
                "internal_record_id": str(current["internal_record_id"])} if changed else None

    # The farmer

    def farmer(self, existing: dict[str, Any], sections: dict[str, list[dict[str, Any]]]) -> None:
        sent: dict[str, Any] = {}
        for name in FARMER_SECTIONS:
            for row in sections.get(name) or []:
                sent.update(resolved(row, self.documents))
        changed = {key: value for key, value in differences(existing, sent).items()
                   if key not in FIXED_FIELDS}
        own = [section for section in self.screens.values()
               if section.section_register_id == self.settings.farmer_register_id]
        own.sort(key=lambda section: PREFERRED.index(section.section_id)
                 if section.section_id in PREFERRED else len(PREFERRED))
        for section in own:
            fields = {key: changed.pop(key) for key in list(changed) if key in section.fields}
            if fields:
                self._add(section, str(existing["internal_record_id"]), [{**fields, "edit_action": "UPDATE"}])
        self.plan.left_out |= set(changed)

    def phones(self, farmer_id: str, sent: list[dict[str, Any]]) -> None:
        section, rows = self._section("farmer_phones"), []
        current = self.register.children("farmer_phones", farmer_id)
        primary = next((phone["phone_number"] for phone in sent if phone.get("is_primary")), None)
        for index, phone in enumerate(sent):
            match = next((row for row in current if row["phone_number"] == phone["phone_number"]), None)
            rows.append(self._row(section, match, phone, link=farmer_id,
                                  new_id=record_id(self.message_id, "farmer_phones", index)))
        numbers = {phone["phone_number"] for phone in sent}
        if primary:
            rows += [{"edit_action": "UPDATE", "internal_record_id": str(row["internal_record_id"]),
                      "is_primary": False}
                     for row in current if row.get("is_primary") and row["phone_number"] not in numbers]
        self._add(section, farmer_id, [row for row in rows if row])

    def membership(self, farmer_id: str, sent: list[dict[str, Any]]) -> None:
        wanted = next((row for row in sent if row), None)
        if not wanted:
            return
        section = self._section("farmer_membership")
        current = self.register.children("membership_details", farmer_id)
        row = self._row(section, current[0] if current else None, wanted, link=farmer_id,
                        new_id=record_id(self.message_id, "farmer_membership", 0))
        self._add(section, farmer_id, [row] if row else [])

    # Lands, and what is on them

    def lands(self, farmer_id: str, sent: list[dict[str, Any]]) -> dict[str, str | None]:
        """land_ref -> the land's id in the register, or None while it is still to be approved."""
        if not sent:
            return {}
        section, rows = self._section("farmer_lands"), []
        current = self.register.children("lands", farmer_id)
        ids: dict[str, str | None] = {}
        for index, source in enumerate(sent):
            land = resolved(source, self.documents)
            reference = str(land.pop("land_ref"))
            new_id = record_id(self.message_id, "farmer_lands", index)
            match = next((row for row in current if str(row["internal_record_id"]) == new_id or (
                land.get("land_id") and row.get("land_id") == land["land_id"])), None)
            if match is None and not land.get("land_id"):
                # Without an id, the same land sent again is recognised by what it says.
                match = next((row for row in current if not row.get("land_id")
                              and row.get("land_ownership_type") == land.get("land_ownership_type")
                              and same(row.get("land_size") or 0, land.get("land_size") or 0)), None)
            ids[reference] = str(match["internal_record_id"]) if match else None
            rows.append(self._row(section, match, land, link=farmer_id, new_id=new_id))
        self._add(section, farmer_id, [row for row in rows if row])
        return ids

    def land_children(self, farmer_id: str, sections: dict[str, list[dict[str, Any]]],
                      lands: dict[str, str | None]) -> None:
        on_land = self.register.children_on_land()
        for name, section_id, table, key in CHILDREN:
            rows: list[dict[str, Any] | None] = []
            held_up = False
            for index, source in enumerate(sections.get(name) or []):
                child = resolved(source, self.documents)
                link = lands.get(str(child.pop("link_land_ref", None))) if on_land else farmer_id
                if link is None:
                    held_up = True
                    break
                match = next((row for row in self.register.children(table, link)
                              if key is None or row.get(key) == child.get(key)), None)
                rows.append(self._row(self._section(section_id), match, child, link=link,
                                      new_id=record_id(self.message_id, name, index)))
            if held_up:
                # The whole section waits: a second request on it would be refused meanwhile.
                self.plan.waiting = True
                continue
            if rows:
                self._add(self._section(section_id), farmer_id, [row for row in rows if row])

    # The household

    def household(self, household_id: str, sections: dict[str, list[dict[str, Any]]]) -> None:
        information = sections.get("household_information") or []
        members = sections.get("hh_members") or []
        if not information and not members:
            return
        screens = self.register.sections(HOUSEHOLD_REGISTER)
        stored = self.register.record("households", household_id)
        section = screens.get("household_information")
        if stored and information and section:
            changed = self._allowed(section, differences(stored, {
                key: value for key, value in information[0].items() if key not in COUNTED_FIELDS}))
            if changed:
                self._add(section, household_id, [{**changed, "edit_action": "UPDATE"}],
                          register_id=HOUSEHOLD_REGISTER)
        section = screens.get(MEMBERS_SECTION)
        if section is None:
            return
        current = self.register.children("household_members", household_id)

        def name(row: dict[str, Any]) -> tuple[str, ...]:
            return tuple(str(row.get(key) or "").casefold() for key in ("first_name", "middle_name", "last_name"))

        rows = []
        for index, member in enumerate(members):
            match = next((row for row in current if name(row) == name(member)), None)
            rows.append(self._row(section, match, member, link=household_id,
                                  new_id=record_id(self.message_id, "hh_members", index)))
        self._add(section, household_id, [row for row in rows if row], register_id=HOUSEHOLD_REGISTER)


def plan_update(register: Register, settings: Settings, *, message_id: str, existing: dict[str, Any],
                payload: dict[str, Any], documents: dict[str, str]) -> Plan:
    """Every change request a farmer's update needs now."""
    sections: dict[str, list[dict[str, Any]]] = payload["sections"]
    farmer_id = str(existing["internal_record_id"])
    planner = Planner(register, settings, message_id, documents)
    if "farmer_identity" in sections:
        planner.farmer(existing, sections)
        planner.phones(farmer_id, sections.get("farmer_phones") or [])
        planner.membership(farmer_id, sections.get("farmer_membership") or [])
        if existing.get("link_internal_record_id"):
            planner.household(str(existing["link_internal_record_id"]), sections)
    lands = planner.lands(farmer_id, sections.get("farmer_lands") or [])
    planner.land_children(farmer_id, sections, lands)
    return planner.plan


def check_land_woredas(existing: dict[str, Any], lands: list[dict[str, Any]]) -> None:
    woreda = reference_woreda(existing.get("geo_code_hierarchy_json"))
    for land in lands:
        if woreda and land.get("__woreda_id") and land["__woreda_id"] != woreda:
            raise WriteRefused(Code.LOCATION_UNMAPPED,
                               f"land {land.get('land_id')}: the kebele does not belong to the "
                               "farmer's registered woreda")


