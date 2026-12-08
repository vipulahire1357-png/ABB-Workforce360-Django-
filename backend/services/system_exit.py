"""Automatic end-of-business-day exits ("System Exit").

At ``WIR_SYSTEM_EXIT_HOUR`` (default 03:00 site time) the business day closes.
Every person who still has an ACCEPTED ENTRY without an ACCEPTED EXIT in an
ended business day receives an ACCEPTED EXIT with remark ``System Exit``.

* Applies to associates and visitors, including people who were deactivated
  or whose visitor pass expired while they were inside.
* The EXIT is stamped with the entry's business date and the moment that
  business day closed (e.g. 03:00 the next morning), so the next business
  day starts clean and history shows exactly when the day was closed.
* Idempotent: running it repeatedly (scheduler, cron, page loads) never
  creates a second exit for the same person and business day. Retired
  Associate IDs are treated as the same person as the current ID.
* On first run it also closes historical open entries, which corrects the
  "on site" counts on the dashboard and in Gate Transactions.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import String, and_, cast, exists, func, literal, or_, select, text, union_all
from sqlalchemy.orm import Session, aliased

from backend import db as legacy_db
from backend.config import settings
from backend.models import Associate, AssociateQrCredentialEvent, GateTransaction
from backend.services.timezone import business_date_for, business_day_end, hour_label, now_local, site_tz

logger = logging.getLogger(__name__)

SYSTEM_EXIT_REMARK = "System Exit"
SYSTEM_EXIT_QR_REFERENCE = "SYSTEM-EXIT"


@dataclass(frozen=True)
class SystemExitCandidate:
    entry_id: int
    person_id: str
    person_type: str
    event_date: date
    entry_timestamp: datetime


def system_exit_remark() -> str:
    """Remark stored on System Exit rows, e.g. 'System Exit (business day closed at 03:00)'."""
    return f"{SYSTEM_EXIT_REMARK} (business day closed at {hour_label(settings.system_exit_hour)})"


def _identity_map():
    """Map every current and retired Associate ID to the associate's primary key."""
    return union_all(
        select(Associate.associate_id.label("public_id"), Associate.id.label("associate_pk")),
        select(
            AssociateQrCredentialEvent.previous_associate_id.label("public_id"),
            AssociateQrCredentialEvent.associate_id.label("associate_pk"),
        ).where(AssociateQrCredentialEvent.previous_associate_id.is_not(None)),
    ).subquery()


def find_open_entries(
    db: Session, current_business_date: date, *, stats: dict | None = None
) -> list[SystemExitCandidate]:
    """Latest accepted ENTRY states from ended business days."""
    id_map = _identity_map()
    entry = aliased(GateTransaction)
    later = aliased(GateTransaction)
    entry_map = aliased(id_map)
    later_map = aliased(id_map)

    def person_key(row, mapping):
        # Associates are keyed by primary key so retired and current IDs match;
        # visitors and unmatched rows fall back to the stored person_id.
        return func.coalesce(literal("A:") + cast(mapping.c.associate_pk, String), row.person_id)

    has_later_accepted_event = exists(
        select(later.id)
        .select_from(later)
        .outerjoin(later_map, and_(later.person_type == "ASSOCIATE", later.person_id == later_map.c.public_id))
        .where(
            later.event_date == entry.event_date,
            later.person_type == entry.person_type,
            later.event_type.in_(("ENTRY", "EXIT")),
            later.validation_result == "ACCEPTED",
            person_key(later, later_map) == person_key(entry, entry_map),
            or_(
                later.scan_timestamp > entry.scan_timestamp,
                and_(later.scan_timestamp == entry.scan_timestamp, later.id > entry.id),
            ),
        )
    )
    rows = db.execute(
        select(
            entry.id,
            entry.person_id,
            entry.person_type,
            entry.event_date,
            entry.scan_timestamp,
            person_key(entry, entry_map).label("person_key"),
        )
        .select_from(entry)
        .outerjoin(entry_map, and_(entry.person_type == "ASSOCIATE", entry.person_id == entry_map.c.public_id))
        .where(
            entry.person_type.in_(("ASSOCIATE", "VISITOR")),
            entry.event_type == "ENTRY",
            entry.validation_result == "ACCEPTED",
            entry.event_date < current_business_date,
            ~has_later_accepted_event,
        )
        .order_by(entry.event_date.asc(), entry.scan_timestamp.asc(), entry.id.asc())
    ).all()

    candidates: list[SystemExitCandidate] = []
    seen: set[tuple[str, str, date]] = set()
    skipped_duplicates = 0
    for row in rows:
        key = (row.person_type, row.person_key, row.event_date)
        if key in seen:  # one exit per person per business day
            skipped_duplicates += 1
            continue
        seen.add(key)
        candidates.append(
            SystemExitCandidate(
                row.id,
                row.person_id,
                row.person_type,
                row.event_date,
                row.scan_timestamp,
            )
        )
    if stats is not None:
        stats["skipped_duplicates"] = skipped_duplicates
    return candidates


def close_open_entries(
    db: Session, current_business_date: date, *, dry_run: bool = False, stats: dict | None = None
) -> int:
    """Insert System Exit rows for every open entry of an ended business day."""
    candidates = find_open_entries(db, current_business_date, stats=stats)
    if dry_run:
        return len(candidates)
    remark = system_exit_remark()
    for candidate in candidates:
        exit_ts = business_day_end(candidate.event_date)
        entry_ts = candidate.entry_timestamp
        if entry_ts.tzinfo is None:
            entry_ts = entry_ts.replace(tzinfo=site_tz())
        if exit_ts <= entry_ts:  # defensive: keep EXIT strictly after ENTRY
            exit_ts = entry_ts + timedelta(seconds=1)
        db.add(
            GateTransaction(
                event_date=candidate.event_date,
                scan_timestamp=exit_ts,
                person_id=candidate.person_id,
                person_type=candidate.person_type,
                event_type="EXIT",
                qr_code_scanned=SYSTEM_EXIT_QR_REFERENCE,
                validation_result="ACCEPTED",
                rejection_reason=None,
                operator_id=None,
                remark=remark,
            )
        )
    db.flush()
    return len(candidates)


def run_due_system_exits(now: datetime | None = None, *, dry_run: bool = False, session_factory=None) -> int:
    """Close all open entries of ended business days in one serialized transaction."""
    if not settings.system_exit_enabled:
        logger.info("System exit skipped because WIR_SYSTEM_EXIT_ENABLED is false")
        return 0
    started = time.monotonic()
    moment = now or now_local()
    current_business_date = business_date_for(moment)
    factory = session_factory or legacy_db.SessionLocal
    try:
        stats = {}
        with factory() as db:
            try:
                if db.get_bind().dialect.name == "sqlite":
                    # Serialize with gate scans so an exit and a scan never interleave.
                    db.execute(text("BEGIN IMMEDIATE"))
                created = close_open_entries(db, current_business_date, dry_run=dry_run, stats=stats)
                if dry_run:
                    db.rollback()
                else:
                    db.commit()
            except Exception:
                db.rollback()
                raise
    except Exception:
        logger.exception("System exit failed business_date=%s", current_business_date)
        raise
    if created and not dry_run:
        logger.info("System exit recorded exits=%d before_business_date=%s", created, current_business_date)
    logger.info(
        "System exit run complete processed=%d skipped_duplicates=%d dry_run=%s elapsed_seconds=%.3f",
        created,
        stats.get("skipped_duplicates", 0),
        dry_run,
        time.monotonic() - started,
    )
    return created
