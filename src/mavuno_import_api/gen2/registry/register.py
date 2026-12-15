"""What the registry holds, read from its database. Nothing here writes.

The account this connects as needs only SELECT on the registry's tables.
"""
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, Engine, text

from ..config import Settings
from ..errors import Code
from ..normalise.text import digits

TEMPORARY_ID_PREFIX = "TEMP-"
TABLES = frozenset({"farmers", "households", "household_members", "farmer_phones", "lands", "crops",
                    "farm_inputs", "livestocks", "membership_details"})


class WriteRefused(Exception):
    """The registry already holds this farmer or national ID. Retrying cannot help."""

    def __init__(self, code: Code, detail: str) -> None:
        super().__init__(detail)
        self.code, self.detail = code, detail


class Skipped(Exception):
    """Nothing to do by rule: the farmer came from ODK, or updates are off."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class HeadNotReady(Exception):
    """The household head is not in the register yet."""


@dataclass(frozen=True)
class Progress:
    stage: str  # gone | draft | pending_approval | rejected | approved | registered
    detail: str | None = None
    internal_record_id: str | None = None
    functional_record_id: str | None = None
    household_internal_record_id: str | None = None


@dataclass(frozen=True)
class Section:
    """A section of a record's screen: where a change request on it goes, and what it may change."""

    section_id: str
    section_register_id: str
    tab_id: str
    fields: frozenset[str]


def reference_woreda(hierarchy_json: Any) -> str | None:
    """The woreda id a farmer's location is under."""
    hierarchy = json.loads(hierarchy_json) if isinstance(hierarchy_json, str) and hierarchy_json else \
        hierarchy_json or {}
    for level in hierarchy.get("hierarchy", []):
        if str(level.get("level_mnemonic")).lower() == "woreda":
            return str(level.get("level_value_id"))
    return None


def _paths(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value.strip()
    elif isinstance(value, dict):
        for nested in value.values():
            yield from _paths(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _paths(nested)


def editable_fields(schema: Any, section_register_id: str) -> frozenset[str]:
    """The fields a section's screen shows: the registry refuses a change request naming any other.

    This follows the registry's own G2PChangeRequestSectionPayloadService.
    """
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            columns = node.get("widget-data-columns")
            if isinstance(columns, list):
                found.update(str(column["column-key"]) for column in columns
                             if isinstance(column, dict) and column.get("column-key"))
            elif node.get("widget") not in ("file", "docs", "documents"):
                for path in _paths(node.get("widget-data-path")):
                    parts = [part for part in path.split(".") if part]
                    if parts and parts[0] == section_register_id:
                        parts = parts[1:]
                    if parts:
                        found.add(parts[0])
            for key in ("widgets", "widget-item"):
                walk(node.get(key))

    if isinstance(schema, dict) and schema.get("section-editable") is not False:
        walk(schema.get("panels"))
    return frozenset(found)


class Register:
    def __init__(self, engine: Engine, settings: Settings) -> None:
        self.engine, self.settings = engine, settings

    # Finding farmers

    def find_farmer(self, pula_id: str, fin: str | None, rid: str | None) -> dict[str, Any] | None:
        """By farm id, then national ID. Two different farmers are never guessed between."""
        with self.engine.connect() as connection:
            return self._find(connection, pula_id, fin, rid)

    @staticmethod
    def _find(connection: Connection, pula_id: str, fin: str | None, rid: str | None, *,
              on_form: bool = False) -> dict[str, Any] | None:
        queries = [("f.pula_id = :value", pula_id)]
        if fin:
            queries.append(("replace(f.foundational_id, ' ', '') = :value", fin))
        if rid:
            queries.append(("f.rid = :value", rid))
        # A form the registry still changes in place: a draft or one awaiting approval
        # (farmer-registry pula_ingest.py). Approved and not yet registered, it is still found,
        # for the delivery to wait.
        source = ("g2p_intake_form_farmers f JOIN g2p_intake_form_submissions s USING (submission_id) "
                  "WHERE s.approval_status IN ('PENDING', 'APPROVED') "
                  "AND s.register_ingest_process_status IS DISTINCT FROM 'PROCESSED' AND "
                  if on_form else "g2p_register_farmers f WHERE f.record_status <> 'ARCHIVED' AND ")
        columns = "f.*, s.submission_id, s.approval_status AS form_approval_status" if on_form else "f.*"
        found: dict[str, dict[str, Any]] = {}
        for where, value in queries:
            for row in connection.execute(text(
                    f"SELECT {columns} FROM {source}{where} LIMIT 2"),  # noqa: S608
                    {"value": value}).mappings():
                found[str(row["internal_record_id"])] = dict(row)
        if len(found) > 1:
            raise WriteRefused(Code.FARMER_MISMATCH, "farm_id and national_id matched different farmers")
        return next(iter(found.values()), None)

    def find_form_farmer(self, pula_id: str, fin: str | None, rid: str | None) -> dict[str, Any] | None:
        """A farmer not registered yet, on a draft or pending form: its row there, with submission_id."""
        with self.engine.connect() as connection:
            return self._find(connection, pula_id, fin, rid, on_form=True)

    def check_can_update(self, row: dict[str, Any], pula_id: str, *, by_national_id: bool = False) -> None:
        if str(row.get("import_source") or "").upper() == "ODK":
            raise Skipped("Existing farmer came from ODK; Pula update skipped.")
        if not self.settings.allow_updates:
            raise Skipped("Existing farmer matched; updates are disabled.")
        # The farm_id is the farmer's Mavuno ID (pula_id). Once stored it never changes here.
        stored = row.get("pula_id")
        if stored == pula_id or (by_national_id and not stored):
            return
        record = row.get("functional_record_id")
        if by_national_id:
            raise WriteRefused(Code.FARMER_MISMATCH,
                               f"national ID belongs to {record}, registered under farm_id {stored}; "
                               "a farm_id is never changed through an update")
        # The registry sets no pula_id through an update, so a farmer registered without one is
        # not linked from here.
        held = f"under farm_id {stored}" if stored else "with no farm_id"
        raise WriteRefused(Code.ID_DUPLICATE, f"national ID is already registered to {record} {held}")

    def household_of(self, head_pula_id: str) -> str:
        with self.engine.connect() as connection:
            rows = connection.execute(text(
                "SELECT link_internal_record_id FROM g2p_register_farmers WHERE pula_id = :pula "
                "AND record_status = 'ACTIVE' AND is_household_head"), {"pula": head_pula_id}).all()
        if len(rows) != 1 or not rows[0][0]:
            raise HeadNotReady(head_pula_id)
        return str(rows[0][0])

    def head_is_registered(self, head_pula_id: str) -> bool:
        try:
            self.household_of(head_pula_id)
        except HeadNotReady:
            return False
        return True

    def lands_with_certificates(self, pula_id: str, fin: str | None, land_ids: list[str]) -> set[str]:
        """Which of these land ids the registered farmer already holds a certificate for.

        Such a certificate is not downloaded again: a re-sent record often carries a link
        that has expired since, and the certificate is already held.
        """
        if not land_ids:
            return set()
        with self.engine.connect() as connection:
            try:
                farmer = self._find(connection, pula_id, fin, None)
            except WriteRefused:
                return set()  # the delivery itself refuses it, with the reason
            if farmer is None:
                return set()
            return {str(value) for value in connection.execute(text(
                "SELECT land_id FROM g2p_register_lands WHERE link_internal_record_id = :farmer "
                "AND record_status = 'ACTIVE' AND land_id = ANY(:lands) "
                "AND certificate_storage_id IS NOT NULL"),
                {"farmer": farmer["internal_record_id"], "lands": land_ids}).scalars()}

    def children(self, table: str, link: str, form: str | None = None) -> list[dict[str, Any]]:
        """A record's rows in the register, or on the form `form` (a submission id)."""
        if table not in TABLES:
            raise ValueError(table)
        where, binds = ("g2p_intake_form_{} WHERE submission_id = :form AND record_status <> 'ARCHIVED'",
                        {"form": form}) if form else ("g2p_register_{} WHERE record_status = 'ACTIVE'", {})
        with self.engine.connect() as connection:
            return [dict(row) for row in connection.execute(text(
                f"SELECT * FROM {where.format(table)} AND link_internal_record_id = :link "  # noqa: S608
                "ORDER BY created_at, internal_record_id"), {"link": link, **binds}).mappings()]

    def record(self, table: str, record_id: str, form: str | None = None) -> dict[str, Any] | None:
        if table not in TABLES:
            raise ValueError(table)
        where, binds = ("g2p_intake_form_{} WHERE submission_id = :form AND", {"form": form}) if form \
            else ("g2p_register_{} WHERE", {})
        with self.engine.connect() as connection:
            row = connection.execute(text(
                f"SELECT * FROM {where.format(table)} internal_record_id = :id"),  # noqa: S608
                {"id": record_id, **binds}).mappings().first()
        return dict(row) if row else None

    def asks_consent(self) -> bool:
        """Whether this registry has the consent question. Older ones do not."""
        with self.engine.connect() as connection:
            return bool(connection.scalar(text(
                "SELECT 1 FROM information_schema.columns WHERE table_name = 'g2p_intake_form_farmers' "
                "AND column_name = 'consent_form' LIMIT 1")))

    # What was submitted

    def ingested(self, sender_id: str, message_id: str) -> tuple[str | None, str | None]:
        """(intake form made from a message, why it failed). Neither: it is still being read."""
        with self.engine.connect() as connection:
            row = connection.execute(text(
                "SELECT c.intake_form_submission_id, CASE "
                "WHEN r.classification_status = 'FAILED' THEN r.classification_latest_error_code "
                "WHEN c.transformation_status = 'FAILED' THEN c.transformation_latest_error_code "
                "WHEN c.ingestion_status = 'FAILED' THEN c.ingestion_latest_error_code END, "
                "'FAILED' IN (r.classification_status, c.transformation_status, c.ingestion_status) "
                "FROM incoming_raw_data r LEFT JOIN incoming_classified_data c USING (ingest_id) "
                "WHERE r.partner_id = :sender AND r.ingest_message_id = :message "
                "ORDER BY r.receipt_date_time DESC LIMIT 1"),
                {"sender": sender_id, "message": message_id}).first()
        if row is None:
            return None, None
        if row[2]:
            return None, f"the registry could not process the message ({row[1] or 'no reason given'})"
        return row[0], None

    def received(self, sender_id: str, message_id: str) -> bool:
        """Whether the registry took this message, whatever has become of it since."""
        with self.engine.connect() as connection:
            return connection.scalar(text(
                "SELECT 1 FROM incoming_raw_data WHERE partner_id = :sender AND ingest_message_id = :message "
                "LIMIT 1"), {"sender": sender_id, "message": message_id}) is not None

    def documents(self, farmer_id: str, sections: dict[str, list[dict[str, Any]]]) -> dict[str, str]:
        """The ids the registry gave a registered farmer's files, by their ref."""
        found: dict[str, str] = {}
        lands = {str(land["land_id"]): land for land in self.children("lands", farmer_id)}
        held = [(row, self.record("farmers", farmer_id)) for row in sections.get("farmer_photo") or []]
        held += [(row, lands.get(str(row.get("land_id")))) for row in sections.get("farmer_lands") or []]
        for row, stored in held:
            for key, value in row.items():
                if isinstance(value, dict) and "__media_ref" in value and (stored or {}).get(key):
                    found[value["__media_ref"]] = str(stored[key])
        return found

    def progress(self, submission_id: str, pula_id: str) -> Progress:
        """Where a submitted farmer is: on the form, in approval, or in the register."""
        with self.engine.connect() as connection:
            form = connection.execute(text(
                "SELECT draft_status, approval_status, remarks, register_ingest_process_last_error_code "
                "FROM g2p_intake_form_submissions WHERE submission_id = :id"),
                {"id": submission_id}).mappings().first()
            if form is None:
                return Progress("gone", "the submission was deleted in the registry")
            if form["draft_status"] != "FINAL":
                return Progress("draft", form["remarks"])
            if form["approval_status"] in ("REJECTED", "CANCELLED"):
                return Progress("rejected", form["remarks"] or form["approval_status"])
            if form["approval_status"] != "APPROVED":
                return Progress("pending_approval")
            farmer = connection.execute(text(
                "SELECT internal_record_id, functional_record_id, link_internal_record_id "
                "FROM g2p_register_farmers WHERE pula_id = :pula AND record_status = 'ACTIVE' LIMIT 1"),
                {"pula": pula_id}).mappings().first()
        functional = str(farmer["functional_record_id"] or "") if farmer else ""
        if not functional or functional.startswith(TEMPORARY_ID_PREFIX):
            # Approved, and the registry's register worker has not written it yet.
            return Progress("approved", form["register_ingest_process_last_error_code"])
        return Progress("registered", None, str(farmer["internal_record_id"]), functional,
                        farmer["link_internal_record_id"])

    def change_request_status(self, ids: list[str]) -> dict[str, tuple[str, str | None]]:
        """id -> (approval status, remarks)."""
        if not ids:
            return {}
        with self.engine.connect() as connection:
            return {str(row[0]): (str(row[1]), row[2]) for row in connection.execute(text(
                "SELECT change_request_id, approval_status, remarks FROM g2p_register_change_requests "
                "WHERE change_request_id = ANY(:ids)"), {"ids": ids})}

    def has_pending_change_request(self, record_id: str, section_id: str) -> bool:
        """Whether a change request on this record's section waits for a decision: the registry
        refuses another meanwhile."""
        with self.engine.connect() as connection:
            return connection.scalar(text(
                "SELECT 1 FROM g2p_register_change_requests WHERE internal_record_id = :record "
                "AND section_id = :section AND approval_status = 'PENDING' LIMIT 1"),
                {"record": record_id, "section": section_id}) is not None

    def sections(self, register_id: str) -> dict[str, Section]:
        """The sections on a register's screens, by id, read fresh: an upgrade can change them."""
        with self.engine.connect() as connection:
            rows = connection.execute(text(
                "SELECT s.section_id, s.section_register_id, t.tab_id, s.section_ui_schema "
                "FROM g2p_register_ui_tabs t JOIN g2p_register_ui_tab_sections ts USING (tab_id) "
                "JOIN g2p_register_sections s ON s.section_id = ts.section_id "
                "WHERE t.register_id = :register AND t.is_active "
                "ORDER BY t.tab_order, ts.section_order"), {"register": register_id}).all()
        out: dict[str, Section] = {}
        for section_id, section_register_id, tab_id, schema in rows:
            if isinstance(schema, str):
                schema = json.loads(schema)
            out.setdefault(section_id, Section(section_id, section_register_id, tab_id,
                                               editable_fields(schema, section_register_id)))
        return out


def national_id(payload: dict[str, Any]) -> tuple[str | None, str | None]:
    """(foundational id, rid) of a mapped payload."""
    identity = payload.get("national_id") or (payload.get("sections", {}).get("farmer_identity")
                                              or [{}])[0]
    return digits(identity.get("foundational_id")) or None, identity.get("rid")
