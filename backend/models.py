from datetime import date, datetime, timezone
from sqlalchemy import String, Integer, Date, DateTime, ForeignKey, CheckConstraint, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column
from backend.db import Base


def utcnow():
    return datetime.now(timezone.utc)


class Associate(Base):
    """An associate (formerly 'worker') registered in the Workforce360 system."""

    __tablename__ = "workers"  # Keep physical table name for backward compatibility with existing data
    __table_args__ = (
        CheckConstraint("status IN ('Active','Inactive')", name="ck_worker_status"),
        Index("ix_workers_name", "name"),
        Index("ix_workers_joining_date_id", "joining_date", "id"),
        Index("ix_workers_aadhaar_last4", "aadhaar_last4"),
        Index("uq_workers_qr_token_hash", "qr_token_hash", unique=True),
        UniqueConstraint("contact_no", name="uq_associate_contact"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # associate_no stores the sequential ID like WF-A-1
    associate_no: Mapped[str] = mapped_column("worker_no", String(40), unique=True, nullable=False, index=True)
    # associate_id stores the unique HMAC-based identifier
    associate_id: Mapped[str] = mapped_column("worker_id", String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    contractor_name: Mapped[str] = mapped_column(String(120), nullable=False)
    joining_date: Mapped[date] = mapped_column(Date, nullable=False)
    contact_no: Mapped[str] = mapped_column(String(16), nullable=False)
    emergency_contact: Mapped[str] = mapped_column(String(16), nullable=False)
    aadhaar_encrypted: Mapped[str | None] = mapped_column(String(512))
    aadhaar_last4: Mapped[str] = mapped_column(String(4), nullable=False)
    photo_path: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False, default="Active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
    qr_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    qr_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    qr_token_encrypted: Mapped[str | None] = mapped_column(String(512), nullable=True)
    qr_credential_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    qr_credential_status: Mapped[str] = mapped_column(String(10), nullable=False, default="LEGACY")


# Backward-compatible alias so imports like `from backend.models import Worker` still work
# during the transition period. New code should use Associate.
Worker = Associate


class Sequence(Base):
    __tablename__ = "sequences"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, nullable=False)


class AssociateQrCredentialEvent(Base):
    __tablename__ = "associate_qr_credential_events"
    __table_args__ = (
        Index("ix_associate_qr_events_associate_created", "associate_id", "created_at"),
        Index("uq_associate_qr_events_previous_id", "previous_associate_id", unique=True),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    associate_id: Mapped[int] = mapped_column(Integer, ForeignKey("workers.id", ondelete="CASCADE"), nullable=False)
    operator_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("admins.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(12), nullable=False)
    credential_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    previous_associate_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    new_associate_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    previous_qr_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    replacement_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    replacement_status: Mapped[str] = mapped_column(String(10), nullable=False, default="SUCCESS")


class Admin(Base):
    __tablename__ = "admins"
    __table_args__ = (CheckConstraint("role IN ('ADMIN', 'GATE', 'CANTEEN')", name="ck_admin_role"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="ADMIN")


class LoginAttempt(Base):
    """Hashed login buckets for short-lived abuse throttling; no username/IP is stored."""

    __tablename__ = "auth_login_attempts"
    __table_args__ = (
        Index("ix_auth_login_attempts_blocked_until", "blocked_until"),
        Index("ix_auth_login_attempts_window_started", "window_started_at"),
    )
    bucket_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Visitor(Base):
    __tablename__ = "visitors"
    __table_args__ = (
        CheckConstraint("status IN ('Active','Inactive')", name="ck_visitor_status"),
        Index("ix_visitors_name", "name"),
        Index("ix_visitors_status", "status"),
        Index("ix_visitors_status_registration_id", "status", "registration_timestamp", "id"),
        Index("ix_visitors_status_aadhaar_last4", "status", "aadhaar_last4"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    visitor_no: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    visitor_id: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    company_name: Mapped[str] = mapped_column(String(120), nullable=False)
    location: Mapped[str] = mapped_column(String(120), nullable=False)
    host: Mapped[str] = mapped_column(String(120), nullable=False)
    purpose: Mapped[str] = mapped_column(String(255), nullable=False)
    contact_no: Mapped[str] = mapped_column(String(16), nullable=False)
    aadhaar_encrypted: Mapped[str | None] = mapped_column(String(512), nullable=True)
    aadhaar_last4: Mapped[str] = mapped_column(String(4), nullable=False)
    photo_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    registration_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expiration_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="Active")
    created_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("admins.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class GateTransaction(Base):
    __tablename__ = "gate_transactions"
    __table_args__ = (
        Index("ix_gate_person_date", "person_id", "event_date"),
        Index("ix_gate_event_date", "event_date"),
        Index("ix_gate_event_scan_id", "event_date", "scan_timestamp", "id"),
        Index(
            "ix_gate_presence_person_scan",
            "person_type",
            "person_id",
            text("scan_timestamp DESC"),
            text("id DESC"),
            sqlite_where=text("validation_result = 'ACCEPTED' AND event_type IN ('ENTRY', 'EXIT')"),
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    scan_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    person_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    person_type: Mapped[str] = mapped_column(
        String(10), nullable=False
    )  # ASSOCIATE, VISITOR (WORKER kept in historical records)
    event_type: Mapped[str | None] = mapped_column(String(10), nullable=True)  # ENTRY, EXIT
    qr_code_scanned: Mapped[str] = mapped_column("barcode_scanned", String(120), nullable=False)
    validation_result: Mapped[str] = mapped_column(String(10), nullable=False)  # ACCEPTED, REJECTED
    rejection_reason: Mapped[str | None] = mapped_column(String(60), nullable=True)
    operator_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("admins.id"), nullable=True)
    remark: Mapped[str | None] = mapped_column(String(120), nullable=True)


class CanteenTransaction(Base):
    __tablename__ = "canteen_transactions"
    __table_args__ = (
        Index("ix_canteen_person_date", "person_id", "business_date"),
        Index("ix_canteen_business_date", "business_date"),
        Index("ix_canteen_business_scan_id", "business_date", "scan_timestamp", "id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    person_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    person_type: Mapped[str] = mapped_column(
        String(10), nullable=False, default="ASSOCIATE", server_default="ASSOCIATE"
    )
    business_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    scan_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    gate_entry_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("gate_transactions.id"), nullable=True)
    operator_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("admins.id"), nullable=True)
    scan_result: Mapped[str] = mapped_column(String(10), nullable=False)  # ACCEPTED, REJECTED
    rejection_reason: Mapped[str | None] = mapped_column(String(60), nullable=True)
    meal_type: Mapped[str | None] = mapped_column(String(12), nullable=True)
    person_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
