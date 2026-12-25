"""Canteen scan validation — four meals per day with time-window enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import Associate, Visitor, GateTransaction, CanteenTransaction
from backend.services.identity import associate_identity_ids, resolve_associate_qr, unknown_qr_reference
from backend.services.timezone import now_local, site_tz

# Meal schedule in IST (inclusive start and end)
MEAL_SCHEDULE = [
    ("Breakfast", time(7, 0), time(9, 0)),
    ("Lunch", time(11, 0), time(14, 0)),
    ("Supper", time(15, 0), time(18, 0)),
    ("Dinner", time(19, 0), time(21, 0)),
]


@dataclass
class CanteenResult:
    accepted: bool
    reason: str = ""
    person: dict[str, Any] | None = None
    gate_entry_time: str | None = None
    transaction_id: int | None = None
    meal_type: str | None = None


def determine_meal_type(scan_ts) -> str | None:
    """Return the current meal name based on scan time, or None if outside all windows."""
    t = scan_ts.time() if hasattr(scan_ts, "time") else scan_ts
    for name, start, end in MEAL_SCHEDULE:
        if start <= t <= end:
            return name
    return None


def _person_associate(a: Associate) -> dict:
    return {
        "person_type": "ASSOCIATE",
        "person_id": a.associate_id,
        "name": a.name,
        "associate_no": a.associate_no,
        "detail": a.contractor_name,
        "photo_url": f"/api/associates/{a.associate_id}/photo",
    }


def _person_visitor(v: Visitor) -> dict:
    return {
        "person_type": "VISITOR",
        "person_id": v.visitor_id,
        "name": v.name,
        "visitor_no": v.visitor_no,
        "detail": v.company_name,
        "photo_url": f"/api/visitors/{v.visitor_id}/photo" if v.photo_path else None,
    }


def _record(
    db,
    person_id,
    person_type,
    person_name,
    business_date,
    scan_ts,
    gate_entry_id,
    operator_id,
    result,
    reason,
    meal_type=None,
):
    txn = CanteenTransaction(
        person_id=person_id,
        person_type=person_type,
        person_name=person_name,
        business_date=business_date,
        scan_timestamp=scan_ts,
        gate_entry_id=gate_entry_id,
        operator_id=operator_id,
        scan_result=result,
        rejection_reason=reason,
        meal_type=meal_type,
    )
    db.add(txn)
    db.flush()
    return txn


def process_scan(db: Session, qr_code: str, operator_id: int | None) -> CanteenResult:
    """Process a canteen scan with 4-meal-per-day enforcement."""
    qr_code = qr_code.strip().upper()
    if not qr_code:
        return CanteenResult(False, "INVALID_ID")

    scan_ts = now_local()
    business_date = scan_ts.date()

    # Determine current meal type
    meal_type = determine_meal_type(scan_ts)
    if meal_type is None:
        return CanteenResult(False, "OUTSIDE_MEAL_HOURS")

    # Resolve person: associate first, then visitor
    associate = resolve_associate_qr(db, qr_code)
    if associate:
        person_id, person_type, person_name = associate.associate_id, "ASSOCIATE", associate.name
        person_ids = associate_identity_ids(db, associate)
        person = _person_associate(associate)
        if associate.status != "Active":
            _record(
                db,
                person_id,
                person_type,
                person_name,
                business_date,
                scan_ts,
                None,
                operator_id,
                "REJECTED",
                "ASSOCIATE_NOT_ELIGIBLE",
                meal_type,
            )
            return CanteenResult(False, "ASSOCIATE_NOT_ELIGIBLE", person, meal_type=meal_type)
    else:
        visitor = db.scalar(select(Visitor).where(Visitor.visitor_id == qr_code))
        if not visitor:
            _record(
                db,
                unknown_qr_reference(qr_code),
                "UNKNOWN",
                None,
                business_date,
                scan_ts,
                None,
                operator_id,
                "REJECTED",
                "PERSON_NOT_FOUND",
                meal_type,
            )
            return CanteenResult(False, "PERSON_NOT_FOUND", meal_type=meal_type)

        person_id, person_type, person_name = visitor.visitor_id, "VISITOR", visitor.name
        person_ids = {person_id}
        person = _person_visitor(visitor)
        exp = visitor.expiration_timestamp
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=site_tz())
        if visitor.status != "Active" or scan_ts > exp:
            if scan_ts > exp:
                visitor.status = "Inactive"
            _record(
                db,
                person_id,
                person_type,
                person_name,
                business_date,
                scan_ts,
                None,
                operator_id,
                "REJECTED",
                "VISITOR_NOT_ELIGIBLE",
                meal_type,
            )
            return CanteenResult(False, "VISITOR_NOT_ELIGIBLE", person, meal_type=meal_type)

    # Check for qualifying gate ENTRY today
    gate_entry = db.scalar(
        select(GateTransaction)
        .where(
            GateTransaction.person_id.in_(person_ids),
            GateTransaction.event_date == business_date,
            GateTransaction.event_type == "ENTRY",
            GateTransaction.validation_result == "ACCEPTED",
        )
        .order_by(GateTransaction.scan_timestamp.asc())
        .limit(1)
    )
    if not gate_entry:
        _record(
            db,
            person_id,
            person_type,
            person_name,
            business_date,
            scan_ts,
            None,
            operator_id,
            "REJECTED",
            "NO_GATE_ENTRY",
            meal_type,
        )
        return CanteenResult(False, "NO_GATE_ENTRY", person, meal_type=meal_type)

    # Check for existing successful scan for THIS meal today
    existing = db.scalar(
        select(CanteenTransaction).where(
            CanteenTransaction.person_id.in_(person_ids),
            CanteenTransaction.business_date == business_date,
            CanteenTransaction.scan_result == "ACCEPTED",
            CanteenTransaction.meal_type == meal_type,
        )
    )
    if existing:
        _record(
            db,
            person_id,
            person_type,
            person_name,
            business_date,
            scan_ts,
            gate_entry.id,
            operator_id,
            "REJECTED",
            "MEAL_ALREADY_CONSUMED",
            meal_type,
        )
        return CanteenResult(
            False, "MEAL_ALREADY_CONSUMED", person, gate_entry.scan_timestamp.isoformat(), meal_type=meal_type
        )

    # Accept
    txn = _record(
        db,
        person_id,
        person_type,
        person_name,
        business_date,
        scan_ts,
        gate_entry.id,
        operator_id,
        "ACCEPTED",
        None,
        meal_type,
    )
    return CanteenResult(
        True, "CANTEEN_SCAN_ACCEPTED", person, gate_entry.scan_timestamp.isoformat(), txn.id, meal_type
    )
