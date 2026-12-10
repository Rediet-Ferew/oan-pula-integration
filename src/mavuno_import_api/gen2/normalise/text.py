"""Pure normalisers for Pula values. None of these touch I/O."""
import re
import unicodedata
from datetime import date, datetime

MAX_NAME_LENGTH = 100
_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+([.][A-Za-z0-9-]+)+$")
# oan-extension derived.py: _ETHIOPIC_NAME
_ETHIOPIC = re.compile("^[\u1200-\u137f\u2d80-\u2ddf\uab00-\uab2f ]+$")
_MOBILE = re.compile(r"^\+?251([79]\d{8})$")
_NATIONAL = re.compile(r"^0?([79]\d{8})$")

# Ethiopian-calendar epoch as a Julian Day Number: 1 Meskerem 1 EC.
_EC_EPOCH_JDN = 1724221


def clean(value: object) -> str | None:
    text = " ".join(str(value).split()) if value is not None else ""
    return text or None


def token(value: object) -> str | None:
    """Case-insensitive enum key; spaces and hyphens are treated as underscores."""
    text = clean(value)
    return re.sub(r"[ \-]+", "_", text.lower()) if text else None


def is_valid_name(value: str) -> bool:
    """farmer-extension name_rules.py: name_issue, character for character."""
    cleaned = unicodedata.normalize("NFC", value.strip())
    return 0 < len(cleaned) <= MAX_NAME_LENGTH and any(char.isalpha() for char in cleaned) and all(
        unicodedata.category(char).startswith(("L", "M")) or char in " '-\u2019" for char in cleaned)


def is_ethiopic(value: str) -> bool:
    return bool(_ETHIOPIC.fullmatch(value))


def valid_email(value: str) -> bool:
    """farmer-extension derived.py: valid_email."""
    return 0 < len(value) <= 254 and bool(_EMAIL.match(value))


def digits(value: object) -> str:
    return re.sub(r"[\s\-]", "", str(value or ""))


def national_phone(value: object) -> str | None:
    """The nine national digits of an Ethiopian mobile number, or None."""
    text = digits(value)
    match = _MOBILE.fullmatch(text) or _NATIONAL.fullmatch(text)
    return match.group(1) if match else None


def parse_date(value: object) -> date | None:
    """A Gregorian ISO date or datetime; None when it is not one."""
    text = clean(value)
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def ec_to_gregorian(year: int, month: int, day: int) -> date:
    """Ethiopian calendar to Gregorian. Months 1-12 have 30 days; Pagume has 5, or 6 before a leap year."""
    pagume = 6 if year % 4 == 3 else 5
    if not (1 <= month <= 13 and 1 <= day <= (30 if month <= 12 else pagume)):
        raise ValueError("not a date in the Ethiopian calendar")
    jdn = _EC_EPOCH_JDN + _ec_year_start(year) + 30 * (month - 1) + day - 1
    return date.fromordinal(jdn - 1721425)


def _ec_year_start(year: int) -> int:
    return 365 * (year - 1) + year // 4


def gregorian_to_ec(value: date) -> str:
    days = value.toordinal() + 1721425 - _EC_EPOCH_JDN
    year = days * 4 // 1461 + 1
    while _ec_year_start(year + 1) <= days:
        year += 1
    while _ec_year_start(year) > days:
        year -= 1
    day_of_year = days - _ec_year_start(year)
    return f"{year:04d}-{day_of_year // 30 + 1:02d}-{day_of_year % 30 + 1:02d}"


def parse_ec_date(value: object) -> date | None:
    text = clean(value)
    if not text:
        return None
    match = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text.split("T")[0])
    if not match:
        return None
    try:
        return ec_to_gregorian(*(int(part) for part in match.groups()))
    except (ValueError, OverflowError):
        return None


def to_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    text = (clean(value) or "").lower()
    if text in ("yes", "true", "1"):
        return True
    if text in ("no", "false", "0"):
        return False
    return None


def split_full_name(value: str) -> tuple[str | None, str | None, str | None]:
    parts = value.split()
    return (parts[0] if parts else None, parts[1] if len(parts) > 1 else None,
            " ".join(parts[2:]) if len(parts) > 2 else None)


def age_today(birth: date, today: date) -> int:
    return today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day))


def birth_date_from_age(age: object, today: date) -> date | None:
    """The birth date stored for someone known only by age: 1 September of (this year - age).

    The rule pula-import_api used, so a farmer sent through either generation gets the same
    date, and the registry's duplicate check (birth date exact) can still match them. The
    Ethiopian twin is converted from it, as for any birth date.
    """
    try:
        years = int(str(age))
    except ValueError:
        return None
    if not 0 <= years <= 120:
        return None
    return date(today.year - years, 9, 1)


