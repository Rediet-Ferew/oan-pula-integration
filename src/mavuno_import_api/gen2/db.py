"""The ledger, in its own Postgres schema beside the service's other tables. Rows are never deleted."""
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .config import get_settings
from .states import ACTIVE_STATES


def utcnow() -> datetime:
    return datetime.now(UTC)


SCHEMA = "pula_gen2"


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


class Intake(Base):
    """One row per record received from Pula. `raw_payload` holds no URLs or file bytes."""

    __tablename__ = "intake"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    batch_reference: Mapped[str | None] = mapped_column(String)
    record_id: Mapped[str | None] = mapped_column(String)
    farm_id: Mapped[str | None] = mapped_column(String, index=True)
    kind: Mapped[str] = mapped_column(String, default="farmer")
    status: Mapped[str] = mapped_column(String)  # accepted | rejected
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    payload_sha256: Mapped[str] = mapped_column(String(64))
    errors: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        Index("ix_intake_batch_reference", "batch_reference"),
        Index("ix_intake_farm_payload", "farm_id", "payload_sha256"),
    )


class Submission(Base):
    """One row per registry message; a household can produce several."""

    __tablename__ = "submission"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    intake_id: Mapped[int] = mapped_column(ForeignKey("intake.id"), index=True)
    role: Mapped[str] = mapped_column(String)  # head | additional_farmer | member_of_household | land_update
    operation: Mapped[str | None] = mapped_column(String)  # created | updated
    member_index: Mapped[int] = mapped_column(Integer, default=0)
    pula_id: Mapped[str] = mapped_column(String(64), index=True)
    reference_id: Mapped[str | None] = mapped_column(String, index=True)
    head_pula_id: Mapped[str | None] = mapped_column(String(64), index=True)
    foundational_id: Mapped[str | None] = mapped_column(String, index=True)
    message_id: Mapped[str] = mapped_column(String, unique=True)
    mapped_payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What the registry has been given so far: the intake form's submission_id, the document id
    # of each file, and the change request of each section (delivery.py).
    delivery: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    internal_record_id: Mapped[str | None] = mapped_column(String)
    functional_record_id: Mapped[str | None] = mapped_column(String)
    error_code: Mapped[str | None] = mapped_column(String)
    error_detail: Mapped[str | None] = mapped_column(Text)
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    depends_on_submission_id: Mapped[int | None] = mapped_column(ForeignKey("submission.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # Nothing is unique on pula_id in the registry, so two live messages for one
        # farmer would register them twice. This stops that here. Land updates only
        # add to a farmer, so several can be waiting.
        Index("uq_submission_active_pula_id", "pula_id", unique=True, postgresql_where=text(
            "role <> 'land_update' AND state IN ("
            + ", ".join(f"'{s}'" for s in sorted(ACTIVE_STATES)) + ")")),
        Index("ix_submission_runnable", "state", "next_attempt_at"),
    )


class Media(Base):
    """A file of one submission. `source_url` is cleared as soon as the bytes are held."""

    __tablename__ = "media"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("submission.id"), index=True)
    ref: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    filename: Mapped[str | None] = mapped_column(String)
    source: Mapped[str] = mapped_column(String)  # url | base64
    source_url: Mapped[str | None] = mapped_column(Text)
    source_url_redacted: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    mime: Mapped[str | None] = mapped_column(String)
    size: Mapped[int | None] = mapped_column(Integer)
    blob: Mapped[bytes | None] = mapped_column(LargeBinary)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String)
    # A required file (an owned land's certificate) that cannot be used fails the farmer.
    required: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))

    __table_args__ = (UniqueConstraint("submission_id", "ref"),)


class FarmerMap(Base):
    __tablename__ = "farmer_map"

    pula_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    reference_id: Mapped[str | None] = mapped_column(String, index=True)
    internal_record_id: Mapped[str] = mapped_column(String)
    functional_record_id: Mapped[str | None] = mapped_column(String)
    household_internal_record_id: Mapped[str | None] = mapped_column(String)
    is_head: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class CrosswalkCode(Base):
    __tablename__ = "crosswalk_code"

    attribute_id: Mapped[str] = mapped_column(String, primary_key=True)
    pula_code: Mapped[str] = mapped_column(String, primary_key=True)
    mds_value_code: Mapped[str] = mapped_column(String)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[str | None] = mapped_column(Text)


class CrosswalkGeo(Base):
    __tablename__ = "crosswalk_geo"

    pula_kebele_code: Mapped[str] = mapped_column(String, primary_key=True)
    kebele_name: Mapped[str] = mapped_column(String)
    pula_woreda_code: Mapped[str] = mapped_column(String, index=True)
    woreda_name: Mapped[str | None] = mapped_column(String)
    pula_zone_code: Mapped[str] = mapped_column(String)
    zone_name: Mapped[str | None] = mapped_column(String)
    pula_region_code: Mapped[str] = mapped_column(String)
    region_name: Mapped[str | None] = mapped_column(String)
    mds_kebele_id: Mapped[str] = mapped_column(String)
    mds_woreda_id: Mapped[str] = mapped_column(String)
    mds_zone_id: Mapped[str] = mapped_column(String)
    mds_region_id: Mapped[str] = mapped_column(String)
    accepted_woreda_codes: Mapped[str] = mapped_column(String)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ApproverReview(Base):
    """What the Pula approver did with an AWE task. Rows are never deleted."""

    __tablename__ = "approver_review"

    task_id: Mapped[str] = mapped_column(String, primary_key=True)
    artifact_id: Mapped[str] = mapped_column(String, index=True)
    artifact_type: Mapped[str] = mapped_column(String)
    stage_order: Mapped[int | None] = mapped_column(Integer)
    decision: Mapped[str] = mapped_column(String)  # approved | left_for_officer
    reason: Mapped[str] = mapped_column(Text)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Event(Base):
    """Append-only audit of state transitions."""

    __tablename__ = "event"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    submission_id: Mapped[int | None] = mapped_column(ForeignKey("submission.id"), index=True)
    intake_id: Mapped[int | None] = mapped_column(ForeignKey("intake.id"), index=True)
    actor: Mapped[str] = mapped_column(String)
    from_state: Mapped[str | None] = mapped_column(String)
    to_state: Mapped[str | None] = mapped_column(String)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().database_url, pool_pre_ping=True)


@lru_cache
def _session_maker() -> sessionmaker[Session]:
    return sessionmaker(get_engine(), expire_on_commit=False)


# Any number, as long as it is always the same one: it keeps two starting services apart.
_SETUP_LOCK = 7_204_318


def ensure_schema() -> None:
    """Create the ledger's tables where they are missing. It never changes one that exists."""
    with get_engine().begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _SETUP_LOCK})
        connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        Base.metadata.create_all(connection)


@contextmanager
def session_scope() -> Iterator[Session]:
    with _session_maker()() as session, session.begin():
        yield session
