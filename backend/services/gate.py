"""Gate entry/exit state machine and scan processing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import Associate, Visitor, GateTransaction
from backend.services.identity import (
    associate_identity_ids,
    resolve_associate_qr,
    resolve_manual_exit_identity,
    safe_scanned_qr_reference,
)
from backend.services.timezone import site_tz, now_local

MIN_MINUTES = 10  # Minimum time between ENTRY and EXIT


@dataclass
class ScanResult:
    accepted: bool
    event_type: str | None = None
    reason: str = ""
    person: dict[str, Any] | None = None
    entry_time: str | None = None
    remaining_seconds: int | None = None
    transaction_id: int | None = None


def _person_associate(a: Associate) -> dict:
    return {
        "person_type": "ASSOCIATE", "person_id": a.associate_id, "name": a.name,
        "detail": a.contractor_name, "associate_no": a.associate_no,
        "photo_url": f"/api/associates/{a.associate_id}/photo", "status": a.status,
    }


def _person_visitor(v: Visitor) -> dict:
    return {
        "person_type": "VISITOR", "person_id": v.visitor_id, "name": v.name,
        "detail": v.company_name, "visitor_no": v.visitor_no,
        "photo_url": f"/api/visitors/{v.visitor_id}/photo" if v.photo_path else None,
        "status": v.status,
    }


def _today_accepted(db: Session, person_id: str, event_date, identity_ids=None):
    """Return today's ACCEPTED gate transactions for a person, ordered by time."""
    person_ids = identity_ids or {person_id}
    return list(db.scalars(
        select(GateTransaction).where(
            GateTransaction.person_id.in_(person_ids),
            GateTransaction.event_date == event_date,
            GateTransaction.validation_result == "ACCEPTED",
        ).order_by(GateTransaction.scan_timestamp.asc())
    ))


def _record(db, *, event_date, scan_ts, person_id, person_type, event_type,
            qr_code, result, reason=None, operator_id=None, remark=None):
    txn = GateTransaction(
        event_date=event_date, scan_timestamp=scan_ts, person_id=person_id,
        person_type=person_type, event_type=event_type, qr_code_scanned=qr_code,
        validation_result=result, rejection_reason=reason, operator_id=operator_id,
        remark=remark,
    )
    db.add(txn)
    db.flush()
    return txn


def _state_machine(db, person_id, person_type, person, qr_code,
                   scan_ts, event_date, operator_id, identity_ids=None) -> ScanResult:
    """Core ENTRY/EXIT state machine applied identically to associates and visitors."""
    accepted = _today_accepted(db, person_id, event_date, identity_ids)
    entries = [t for t in accepted if t.event_type == "ENTRY"]
    exits = [t for t in accepted if t.event_type == "EXIT"]

    # Already completed ENTRY+EXIT pair today
    if exits:
        _record(db, event_date=event_date, scan_ts=scan_ts, person_id=person_id,
                person_type=person_type, event_type="ENTRY", qr_code=qr_code,
                result="REJECTED", reason="ALREADY_COMPLETED", operator_id=operator_id)
        et = entries[0].scan_timestamp.isoformat() if entries else None
        return ScanResult(False, None, "ALREADY_COMPLETED", person, et)

    # First scan today — ENTRY
    if not entries:
        txn = _record(db, event_date=event_date, scan_ts=scan_ts, person_id=person_id,
                      person_type=person_type, event_type="ENTRY", qr_code=qr_code,
                      result="ACCEPTED", operator_id=operator_id)
        return ScanResult(True, "ENTRY", "ENTRY_ACCEPTED", person,
                          scan_ts.isoformat(), transaction_id=txn.id)

    # Has ENTRY, no EXIT — check 10-minute rule using server timestamps
    entry_ts = entries[0].scan_timestamp
    if entry_ts.tzinfo is None:
        entry_ts = entry_ts.replace(tzinfo=site_tz())
    elapsed = (scan_ts - entry_ts).total_seconds() / 60.0

    if elapsed < MIN_MINUTES:
        remaining = max(0, int((MIN_MINUTES - elapsed) * 60))
        _record(db, event_date=event_date, scan_ts=scan_ts, person_id=person_id,
                person_type=person_type, event_type="EXIT", qr_code=qr_code,
                result="REJECTED", reason="NOT_YET_ELIGIBLE", operator_id=operator_id)
        return ScanResult(False, "EXIT", "NOT_YET_ELIGIBLE", person,
                          entries[0].scan_timestamp.isoformat(), remaining)

    # EXIT accepted
    txn = _record(db, event_date=event_date, scan_ts=scan_ts, person_id=person_id,
                  person_type=person_type, event_type="EXIT", qr_code=qr_code,
                  result="ACCEPTED", operator_id=operator_id)
    return ScanResult(True, "EXIT", "EXIT_ACCEPTED", person,
                      entries[0].scan_timestamp.isoformat(), transaction_id=txn.id)


def process_scan(db: Session, qr_code: str, operator_id: int | None) -> ScanResult:
    """Process a gate QR scan: resolve person, validate, and apply state machine."""
    qr_code = qr_code.strip().upper()
    if not qr_code:
        return ScanResult(False, None, "INVALID_ID")

    scan_ts = now_local()
    event_date = scan_ts.date()

    # --- Try associate ---
    associate = resolve_associate_qr(db, qr_code)
    if associate:
        qr_reference = safe_scanned_qr_reference(qr_code, associate_id=associate.associate_id)
        person = _person_associate(associate)
        if associate.status != "Active":
            _record(db, event_date=event_date, scan_ts=scan_ts, person_id=associate.associate_id,
                    person_type="ASSOCIATE", event_type="ENTRY", qr_code=qr_reference,
                    result="REJECTED", reason="ASSOCIATE_INACTIVE", operator_id=operator_id)
            return ScanResult(False, None, "ASSOCIATE_INACTIVE", person)
        return _state_machine(db, associate.associate_id, "ASSOCIATE", person,
                              qr_reference, scan_ts, event_date, operator_id,
                              associate_identity_ids(db, associate))

    # --- Try visitor ---
    visitor = db.scalar(select(Visitor).where(Visitor.visitor_id == qr_code))
    if visitor:
        person = _person_visitor(visitor)
        if visitor.status != "Active":
            _record(db, event_date=event_date, scan_ts=scan_ts, person_id=visitor.visitor_id,
                    person_type="VISITOR", event_type="ENTRY", qr_code=qr_code,
                    result="REJECTED", reason="VISITOR_INACTIVE", operator_id=operator_id)
            return ScanResult(False, None, "VISITOR_INACTIVE", person)
        # Check expiration
        exp = visitor.expiration_timestamp
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=site_tz())
        if scan_ts > exp:
            visitor.status = "Inactive"
            _record(db, event_date=event_date, scan_ts=scan_ts, person_id=visitor.visitor_id,
                    person_type="VISITOR", event_type="ENTRY", qr_code=qr_code,
                    result="REJECTED", reason="VISITOR_EXPIRED", operator_id=operator_id)
            person["status"] = "Inactive"
            return ScanResult(False, None, "VISITOR_EXPIRED", person)
        return _state_machine(db, visitor.visitor_id, "VISITOR", person,
                              qr_code, scan_ts, event_date, operator_id)

    # --- Unknown ID ---
    qr_reference = safe_scanned_qr_reference(qr_code)
    _record(db, event_date=event_date, scan_ts=scan_ts, person_id=qr_reference,
            person_type="UNKNOWN", event_type="ENTRY", qr_code=qr_reference,
            result="REJECTED", reason="INVALID_ID", operator_id=operator_id)
    return ScanResult(False, None, "INVALID_ID")


def process_manual_exit(db: Session, identifier: str, operator_id: int | None) -> ScanResult:
    """Process a manual exit for an associate (from 22:00 site time) or visitor (from 20:00).

    Manual exit is allowed only when:
    - The person has an ACCEPTED ENTRY today with no EXIT today
    - Current time is at or after the respective cutoff
    """
    identity = "".join(str(identifier or "").split()).upper()
    if not identity:
        return ScanResult(False, None, "INVALID_ID")

    scan_ts = now_local()
    event_date = scan_ts.date()
    person_record, resolution_reason = resolve_manual_exit_identity(db, identity)
    if person_record is None:
        return ScanResult(False, None, resolution_reason)

    if isinstance(person_record, Associate):
        associate = person_record
        person = _person_associate(associate)
        if associate.status != "Active":
            return ScanResult(False, None, "ASSOCIATE_INACTIVE", person)
        # Associates: manual exit allowed only after 22:00 IST
        if scan_ts.hour < 22:
            return ScanResult(False, None, "MANUAL_EXIT_NOT_AVAILABLE", person)
        accepted = _today_accepted(
            db, associate.associate_id, event_date, associate_identity_ids(db, associate)
        )
        entries = [t for t in accepted if t.event_type == "ENTRY"]
        exits = [t for t in accepted if t.event_type == "EXIT"]
        if not entries:
            return ScanResult(False, None, "NO_ENTRY_TODAY", person)
        if exits:
            return ScanResult(False, None, "ALREADY_EXITED", person)
        qr_reference = safe_scanned_qr_reference(identity, associate_id=associate.associate_id)
        txn = _record(db, event_date=event_date, scan_ts=scan_ts, person_id=associate.associate_id,
                      person_type="ASSOCIATE", event_type="EXIT", qr_code=qr_reference,
                      result="ACCEPTED", operator_id=operator_id, remark="Manual Exit")
        return ScanResult(True, "EXIT", "MANUAL_EXIT_ACCEPTED", person,
                          entries[0].scan_timestamp.isoformat(), transaction_id=txn.id)

    visitor = person_record
    person = _person_visitor(visitor)
    if visitor.status != "Active":
        return ScanResult(False, None, "VISITOR_INACTIVE", person)
    # Visitors: manual exit allowed only from 20:00 site-local time.
    if scan_ts.hour < 20:
        return ScanResult(False, None, "MANUAL_EXIT_NOT_AVAILABLE", person)
    accepted = _today_accepted(db, visitor.visitor_id, event_date)
    entries = [t for t in accepted if t.event_type == "ENTRY"]
    exits = [t for t in accepted if t.event_type == "EXIT"]
    if not entries:
        return ScanResult(False, None, "NO_ENTRY_TODAY", person)
    if exits:
        return ScanResult(False, None, "ALREADY_EXITED", person)
    txn = _record(db, event_date=event_date, scan_ts=scan_ts, person_id=visitor.visitor_id,
                  person_type="VISITOR", event_type="EXIT", qr_code=identity,
                  result="ACCEPTED", operator_id=operator_id, remark="Manual Exit")
    return ScanResult(True, "EXIT", "MANUAL_EXIT_ACCEPTED", person,
                      entries[0].scan_timestamp.isoformat(), transaction_id=txn.id)
