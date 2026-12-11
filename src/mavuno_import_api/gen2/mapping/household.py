"""The household on the head's intake: OAN requires the roster to match its counts."""
from typing import TYPE_CHECKING, Any

from ..contract.models import FarmerRecord
from ..errors import Code
from ..normalise.text import birth_date_from_age, clean, parse_date, parse_ec_date, split_full_name
from .result import compact

if TYPE_CHECKING:
    from .farmer import FarmerMapper


def household_sections(record: FarmerRecord, head: dict[str, Any],
                       mapper: "FarmerMapper") -> dict[str, list[Any]]:
    report = mapper.report
    members = [compact({"first_name": head.get("first_name"), "middle_name": head.get("middle_name"),
                         "last_name": head.get("last_name"), "gender": head.get("gender"),
                         "birth_date": head.get("birth_date"), "is_head": True})]
    for index, farmer in enumerate(record.additional_farmers):
        path = f"additional_farmers[{index}]"
        english = farmer.names.english
        # As on the farmer's own record (FarmerMapper.demographics): an age alone gives an estimated date.
        sent = farmer.demographics
        birth = parse_date(sent.birthdate) or (
            None if sent.birthdate else birth_date_from_age(sent.age, mapper.today))
        members.append(compact({
            "first_name": clean(english.given), "middle_name": clean(english.family),
            "last_name": clean(english.grandfather),
            "gender": mapper.crosswalk.code("GENDER", farmer.demographics.gender),
            "birth_date": birth.isoformat() if birth else None, "is_head": False,
            "relationship_to_the_head": mapper.code("RELATIONSHIP", farmer.relationship_to_head or "member",
                                                    f"{path}.relationship_to_head")}))
    for index, member in enumerate(record.other_household_members):
        path = f"other_household_members[{index}]"
        full_name = clean(member.names.english_full_name)
        if full_name is None:
            report.error(Code.CONTRACT_INVALID, f"{path}.names.english_full_name", "is required")
            continue
        first, middle, last = split_full_name(full_name)
        birth = parse_ec_date(member.birthdate)
        if member.birthdate and birth is None:
            report.error(Code.CONTRACT_INVALID, f"{path}.birthdate", "must be an Ethiopian-calendar date")
        elif birth and birth > mapper.today:
            report.error(Code.CONTRACT_INVALID, f"{path}.birthdate", "cannot be in the future")
        members.append(compact({
            "first_name": first, "middle_name": middle, "last_name": last,
            "gender": mapper.code("GENDER", member.gender, f"{path}.gender", required=True),
            "birth_date": birth.isoformat() if birth else None, "is_head": False,
            "relationship_to_the_head": mapper.code("RELATIONSHIP", member.relationship_to_head or "member",
                                                    f"{path}.relationship_to_head")}))
    males = sum(str(member.get("gender")).upper() == "MALE" for member in members)
    females = sum(str(member.get("gender")).upper() == "FEMALE" for member in members)
    summary = record.household.summary
    if summary.size_of_family is not None and summary.size_of_family != len(members):
        report.warn(Code.CONTRACT_INVALID, "household.summary.size_of_family",
                    f"says {summary.size_of_family}, roster has {len(members)}; the roster was used")
    head_name = " ".join(head[key] for key in ("first_name", "middle_name", "last_name") if head.get(key))
    return {
        "household_information": [compact({
            "household_head": head_name, "size_of_group": len(members), "number_of_male_members": males,
            "number_of_female_members": females,
            "other_farmer_in_household": bool(record.additional_farmers),
            # Required yes/no. ODK answers it from members' own land; Pula sends no land for
            # members, so it is No, as ODK derives for a household with none (odk/transform.py).
            "other_land_owner": False})],
        "hh_members": members,
    }
