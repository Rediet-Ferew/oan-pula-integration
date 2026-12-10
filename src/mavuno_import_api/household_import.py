"""Household writes using the farmer import's existing PostgreSQL transaction."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime
import hashlib
import json

from .odoo_direct_db import (
    _birthdate_values, _clean_text, _ethiopian_to_gregorian, _format_uid, _is_finalized_farmer_odk_ack_id,
    _is_valid_name_part, _mavuno_farm_id, _parse_date, _selection,
    _validate_farmer_payload, _configured_update_fields, _should_update_section,
)

_ROLE_REL = "g2p_group_membership_g2p_group_membership_kind_rel"


class HouseholdImporter:
    def __init__(self, writer):
        self.writer = writer
        self.cursor = writer.cursor

    def _lock(self, key):
        lock_id = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
        self.cursor.execute("SELECT pg_advisory_xact_lock(%s)", (lock_id,))

    def lock_identities(self, payload):
        # Lock before searching/creating individuals, including shared member IDs.
        # The same sorted order across batches avoids advisory-lock deadlocks.
        keys = set()
        for person in [payload, *(payload.get("additional_farmers") or [])]:
            if not isinstance(person, dict):
                raise ValueError("Each additional_farmers entry must be an object.")
            identifiers = {
                "farm": _mavuno_farm_id(person),
                "uid": _format_uid(person.get("uid")) or person.get("uid"),
                "rid": person.get("rid"), "fan": person.get("fan"),
            }
            for kind, value in identifiers.items():
                if value:
                    keys.add(f"mavuno:individual:{kind}:{value}")
        for key in sorted(keys):
            self._lock(key)

    def _kind(self, name, *, membership=False):
        table = "g2p_group_membership_kind" if membership else "g2p_group_kind"
        # Serialize lookup creation across workers; these models lack SQL uniqueness.
        # One shared lock also gives different role orders a consistent lock order.
        self.cursor.execute(f"SELECT id FROM {table} WHERE lower(name) = lower(%s) ORDER BY id", (name,))
        rows = self.cursor.fetchall()
        if not rows:
            self._lock("mavuno:household:kinds")
            self.cursor.execute(f"SELECT id FROM {table} WHERE lower(name) = lower(%s) ORDER BY id", (name,))
            rows = self.cursor.fetchall()
        if len(rows) > 1:
            raise ValueError(f"Ambiguous {table} kind: {name}")
        if rows:
            return rows[0][0]
        extra_column = ", is_unique" if membership else ""
        extra_value = ", %s" if membership else ""
        params = (name, name.lower() == "head") if membership else (name,)
        self.cursor.execute(
            f"INSERT INTO {table} (name, create_date, write_date{extra_column}) "
            f"VALUES (%s, NOW(), NOW(){extra_value}) RETURNING id", params,
        )
        return self.cursor.fetchone()[0]

    def _active_households(self, individual, kind):
        self.cursor.execute(
            '''SELECT m.id, m."group"
               FROM g2p_group_membership m JOIN res_partner g ON g.id = m."group"
               WHERE m.individual = %s AND g.kind = %s AND g.is_group = TRUE
                 AND g.is_registrant = TRUE
                 AND (m.ended_date IS NULL OR m.ended_date > NOW())
               ORDER BY m.id''', (individual, kind),
        )
        return self.cursor.fetchall()

    def ensure_household(self, head_id, payload):
        self.cursor.execute("SELECT id FROM res_partner WHERE id = %s FOR UPDATE", (head_id,))
        if not self.cursor.fetchone():
            raise ValueError("Household head does not exist.")
        household_kind = self._kind("Household")
        existing = self._active_households(head_id, household_kind)
        if len(existing) > 1:
            raise ValueError("Household head has multiple household memberships; resolve them before importing.")
        if existing:
            household_id = existing[0][1]
            self.cursor.execute(
                "SELECT active, disabled FROM res_partner WHERE id = %s FOR UPDATE", (household_id,)
            )
            active, disabled = self.cursor.fetchone()
            if not active or disabled:
                raise ValueError("The head's household is archived or disabled.")
        else:
            # Copy resolved location and import metadata, not individual IDs or land.
            self.cursor.execute(
                '''INSERT INTO res_partner (
                    company_id, name, complete_name, is_group, is_registrant, is_company,
                    active, state, kind, registration_date, region, zone, woreda, kebele,
                    enumerator_id, rec_import_source, create_date, write_date
                ) SELECT company_id, name, name, TRUE, TRUE, FALSE, TRUE, 'draft', %s,
                    CURRENT_DATE, region, zone, woreda, kebele, enumerator_id,
                    rec_import_source, NOW(), NOW() FROM res_partner WHERE id = %s RETURNING id''',
                (household_kind, head_id),
            )
            household_id = self.cursor.fetchone()[0]
            self.cursor.execute(
                "UPDATE res_partner SET commercial_partner_id = id WHERE id = %s", (household_id,)
            )
        self._membership(household_id, head_id, "Head")
        self.cursor.execute(
            '''UPDATE res_partner g SET region = h.region, zone = h.zone, woreda = h.woreda,
               kebele = h.kebele, write_date = NOW()
               FROM res_partner h WHERE g.id = %s AND h.id = %s''', (household_id, head_id),
        )
        member_farmers = []
        seen = {head_id}
        for index, member in enumerate(payload.get("additional_farmers") or []):
            try:
                person_id, mapped, imported = self._farmer(member, payload, household_id)
                self._add_member(household_id, household_kind, person_id, member, seen)
                if imported:
                    member_farmers.append((person_id, mapped))
            except ValueError as exc:
                raise ValueError(f"additional_farmers[{index}]: {exc}") from exc
        for index, member in enumerate(payload.get("other_household_members") or []):
            try:
                person_id = self._non_farmer(member, head_id, household_id)
                self._add_member(household_id, household_kind, person_id, member, seen)
            except ValueError as exc:
                raise ValueError(f"other_household_members[{index}]: {exc}") from exc
        # This stored indicator normally gets recomputed by Odoo's ORM hooks.
        self.cursor.execute(
            '''UPDATE res_partner SET z_ind_grp_num_individuals = (
                 SELECT COUNT(*) FROM g2p_group_membership m
                 JOIN res_partner p ON p.id = m.individual
                 WHERE m."group" = %s AND p.disabled IS NULL
                   AND (m.ended_date IS NULL OR m.ended_date > NOW())
               ), write_date = NOW() WHERE id = %s''', (household_id, household_id),
        )
        return member_farmers

    def _add_member(self, household_id, household_kind, person_id, member, seen):
        if person_id in seen:
            raise ValueError("The same individual appears more than once in the household payload.")
        seen.add(person_id)
        existing = self._active_households(person_id, household_kind)
        if len(existing) > 1 or any(group != household_id for _, group in existing):
            raise ValueError("Individual already belongs to another household or has duplicate memberships.")
        role = _clean_text(member.get("household_relationship")) or "Member"
        role = {"wife": "Wife - Head", "husband": "Husband - Head"}.get(role.lower(), role)
        if role.lower() == "head" or _selection(member.get("hh_is_household_head")) == "yes":
            raise ValueError("Additional members cannot be household heads.")
        self._membership(household_id, person_id, role)

    def _membership(self, group, individual, role):
        kind = self._kind(role, membership=True)
        self.cursor.execute(
            f'''SELECT m.individual FROM g2p_group_membership m
                JOIN {_ROLE_REL} r ON r.g2p_group_membership_id = m.id
                WHERE m."group" = %s AND r.g2p_group_membership_kind_id = %s
                  AND m.individual <> %s
                  AND (m.ended_date IS NULL OR m.ended_date > NOW())
                  AND (%s = 'Head' OR EXISTS (
                    SELECT 1 FROM g2p_group_membership_kind k WHERE k.id = %s AND k.is_unique = TRUE
                  )) LIMIT 1''', (group, kind, individual, role, kind),
        )
        if self.cursor.fetchone():
            raise ValueError(f"Household already has another individual with unique role {role}.")
        if role == "Head":
            self.cursor.execute(
                '''SELECT m.individual FROM g2p_group_membership m
                   JOIN res_partner p ON p.id = m.individual
                   WHERE m."group" = %s AND m.individual <> %s AND p.hh_is_household_head = 'yes'
                     AND (m.ended_date IS NULL OR m.ended_date > NOW()) LIMIT 1''', (group, individual),
            )
            if self.cursor.fetchone():
                raise ValueError("Household already has another individual marked as head.")
        self.cursor.execute(
            'SELECT id, ended_date FROM g2p_group_membership WHERE "group" = %s AND individual = %s ORDER BY id',
            (group, individual),
        )
        rows = self.cursor.fetchall()
        if len(rows) > 1:
            raise ValueError("Duplicate household memberships already exist.")
        if rows:
            membership, ended = rows[0]
            if ended is not None and ended <= datetime.utcnow():
                raise ValueError("An ended membership exists; reactivate it explicitly before importing.")
        else:
            self.cursor.execute(
                '''INSERT INTO g2p_group_membership (
                   "group", individual, start_date, status, is_ended, create_date, write_date
                   ) VALUES (%s, %s, NOW(), 'active', FALSE, NOW(), NOW()) RETURNING id''', (group, individual),
            )
            membership = self.cursor.fetchone()[0]
        self.cursor.execute(
            f'''INSERT INTO {_ROLE_REL} (g2p_group_membership_id, g2p_group_membership_kind_id)
                SELECT %s, %s WHERE NOT EXISTS (
                    SELECT 1 FROM {_ROLE_REL}
                    WHERE g2p_group_membership_id = %s AND g2p_group_membership_kind_id = %s
                )''', (membership, kind, membership, kind),
        )

    def _member_key(self, member, group, *, farmer):
        reference = _clean_text(member.get("membership_reference_id") or member.get("odk_reference_id"))
        if reference:
            identity = ["reference", reference]
        elif farmer:
            identity = next(
                [kind, member[kind]] for kind in ("uid", "rid", "fan") if member.get(kind)
            )
        else:
            # Stable across list reordering and identical retries. A supplied reference
            # is necessary if names/birthdate/gender may be corrected later.
            identity = ["demographics", *[
                " ".join(str(member.get(key) or "").split()).casefold()
                for key in ("name", "gender", "birthdate", "birthdate_ec")
            ]]
        digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
        return f"{group}:{'farmer' if farmer else 'member'}:{digest}"

    def _find_member_key(self, key):
        self.cursor.execute(
            "SELECT id FROM res_partner WHERE additional_g2p_info::jsonb ->> 'mavuno_household_member_key' = %s ORDER BY id",
            (key,),
        )
        rows = self.cursor.fetchall()
        if len(rows) > 1:
            raise ValueError("Multiple individuals match the household member reference.")
        return rows[0][0] if rows else None

    def _save_member_key(self, person, key):
        self.cursor.execute(
            '''UPDATE res_partner SET additional_g2p_info = (
                COALESCE(additional_g2p_info::jsonb, '{}'::jsonb)
                || jsonb_build_object('mavuno_household_member_key', %s::text)
               ) WHERE id = %s''', (key, person),
        )

    def _farmer(self, member, head, group):
        if not isinstance(member, dict):
            raise ValueError("Each member must be an object.")
        payload = deepcopy(member)
        # Household context is shared; individual IDs and personal details are not.
        for key in (
            "region", "zone", "woreda", "kebele", "primary_Language", "size_of_family",
            "number_of_children_in_family", "number_of_males_in_family", "number_of_females_in_family",
            "data_enumerator_name", "data_enumerator_odk_id", "odk_submission_date", "submission_time",
        ):
            if payload.get(key) in (None, ""):
                payload[key] = head.get(key)
        if _selection(payload.get("hh_is_household_head")) == "yes":
            raise ValueError("Additional farmers cannot be household heads.")
        payload.update(is_farmer="yes", hh_is_household_head="no")
        _validate_farmer_payload(payload, require_mavuno_id=False)
        key = self._member_key(payload, group, farmer=True)
        identified = self.writer.find_existing_partner(payload)
        tracked = self._find_member_key(key)
        if identified and tracked and identified != tracked:
            raise ValueError("Member reference and national identifier identify different people.")
        person = identified or tracked
        if person:
            self.cursor.execute("SELECT hh_is_household_head, is_group, active, disabled FROM res_partner WHERE id = %s FOR UPDATE", (person,))
            is_head, is_group, active, disabled = self.cursor.fetchone()
            if is_head == "yes" or is_group:
                raise ValueError("Additional farmer matches a household head or group.")
            if not active or disabled:
                raise ValueError("Additional farmer is archived or disabled.")
            protected = self.writer.partner_import_source(person) == "odk" or _is_finalized_farmer_odk_ack_id(
                self.writer.finalized_farmer_odk_ack_id(person)
            )
            if protected or not getattr(self.writer.settings, "import_allow_updates", True):
                return person, payload, False
            update_fields = _configured_update_fields(self.writer.settings)
            self.writer.update_partner(person, payload, update_fields=update_fields)
        else:
            person = self.writer.create_partner(payload)
            update_fields = None
        if _should_update_section(update_fields, "ids", "uid", "rid", "fan", "mavuno_farmer_id"):
            self.writer.upsert_ids(person, payload)
        if _should_update_section(update_fields, "phones", "phone", "mobile", "phone_ids", "has_personal_phone"):
            self.writer.upsert_phones(person, payload)
        if _should_update_section(update_fields, "land", "land_information_ids"):
            self.writer.upsert_land(person, payload.get("land_information_ids") or [], create_land_certificates=False)
        else:
            payload["land_information_ids"] = []
        if _should_update_section(update_fields, "crops", "crop_information_ids"):
            self.writer.upsert_crops(person, payload.get("crop_information_ids") or [])
        if _should_update_section(update_fields, "livestock", "livestock_information_ids"):
            self.writer.upsert_livestock(person, payload.get("livestock_information_ids") or [])
        if _should_update_section(update_fields, "many2many", "hh_income_type", "type_of_machinery",
                                  "finance_accesses", "crop_water_sources", "livestock_water_sources"):
            self.writer.replace_many2many(person, payload)
        self.writer.enqueue_farmer_id_generation(person)
        self._save_member_key(person, key)
        return person, payload, True

    def _non_farmer(self, member, head_id, group):
        if not isinstance(member, dict):
            raise ValueError("Each member must be an object.")
        if _selection(member.get("is_farmer")) == "yes":
            raise ValueError("Farmer members must be supplied in additional_farmers.")
        name = _clean_text(member.get("name"))
        if not name or not _is_valid_name_part(name):
            raise ValueError("A valid member name is required.")
        gender = _selection(member.get("gender"))
        if not gender or not self.writer._gender_value_exists(gender):
            raise ValueError("A valid member gender is required.")
        for key, parse in (("birthdate", _parse_date), ("birthdate_ec", _ethiopian_to_gregorian)):
            if member.get(key) and parse(member[key]) is None:
                raise ValueError(f"Invalid member {key}.")
        birthdate, birthdate_ec = _birthdate_values(member)
        if birthdate and birthdate > date.today():
            raise ValueError("Member birthdate cannot be in the future.")
        key = self._member_key(member, group, farmer=False)
        person = self._find_member_key(key)
        if person:
            self.cursor.execute("SELECT active, disabled, is_farmer, hh_is_household_head FROM res_partner WHERE id = %s FOR UPDATE", (person,))
            active, disabled, is_farmer, is_head = self.cursor.fetchone()
            if not active or disabled or is_farmer == "yes" or is_head == "yes":
                raise ValueError("Tracked member is archived, disabled, or now a farmer/head; resolve before importing.")
            return person
        parts = name.split(maxsplit=2)
        parts += [None] * (3 - len(parts))
        self.cursor.execute(
            '''INSERT INTO res_partner (
                company_id, name, complete_name, given_name, family_name, gf_name_eng,
                gender, birthdate, birthdate_ec, is_registrant, is_group, is_company,
                is_farmer, hh_is_household_head, active, state, registration_date,
                region, zone, woreda, kebele, "primary_Language", enumerator_id,
                rec_import_source, create_date, write_date
            ) SELECT company_id, %s, %s, %s, %s, %s, %s, %s, %s,
                TRUE, FALSE, FALSE, 'no', 'no', TRUE, 'draft', CURRENT_DATE,
                region, zone, woreda, kebele, "primary_Language", enumerator_id,
                rec_import_source, NOW(), NOW() FROM res_partner WHERE id = %s RETURNING id''',
            (name, name, *parts, gender, birthdate, birthdate_ec, head_id),
        )
        person = self.cursor.fetchone()[0]
        self.cursor.execute("UPDATE res_partner SET commercial_partner_id = id WHERE id = %s", (person,))
        for name_key, columns in (
            ("name_amharic", ("first_name_amh", "family_name_amh", "gf_name_amh")),
            ("name_other", ("first_name_other", "family_name_other", "gf_name_other")),
        ):
            local_name = _clean_text(member.get(name_key))
            if local_name:
                parts = local_name.split(maxsplit=2)
                parts += [None] * (3 - len(parts))
                self.cursor.execute(
                    f"UPDATE res_partner SET {', '.join(column + ' = %s' for column in columns)} WHERE id = %s",
                    (*parts, person),
                )
        self._save_member_key(person, key)
        return person
