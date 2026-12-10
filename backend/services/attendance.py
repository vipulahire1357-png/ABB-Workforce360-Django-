"""Attendance Overview — derived from accepted Associate ENTRY gate transactions.

Workforce360 has no attendance, shift, weekly-off, holiday or leave tables.
Attendance is therefore *derived* from ``gate_transactions``:

* An associate is **present** on a business date when at least one
  ``ACCEPTED`` ``ENTRY`` transaction exists for that date. Several entries on
  the same business date count once. ``EXIT`` rows (including Manual Exit and
  the 03:00 System Exit) never create attendance.
* ``GateTransaction.event_date`` already stores the gate *business date*
  (``backend.services.timezone.business_date_for``; the day rolls over at
  ``WIR_SYSTEM_EXIT_HOUR``, default 03:00 site time), so no timestamp
  arithmetic is repeated here.
* Retired Associate IDs (``associate_qr_credential_events.previous_associate_id``)
  are mapped back to the associate's primary key so history survives an
  "Replace ID & QR" action. Historical ``WORKER`` person types are included;
  visitors are excluded.
* Without schedule data a missing entry is reported as **No Entry Recorded**,
  never as a confirmed absence. The only "not applicable" days the data can
  support are days before ``joining_date`` and future days.
* Rates use **completed** business days only (before the current business
  date). Today's entries are shown, but a missing entry today is "pending".
* The expected roster is the set of *currently Active* associates (status
  history is not stored). Inactive associates are listed on request with
  their recorded entries only; their no-entry days are "not tracked".

All aggregation runs in SQL (``COUNT(DISTINCT ...)`` grouped by date,
associate or month); individual gate transactions are never loaded.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable

from sqlalchemy import Integer, and_, case, cast, extract, func, or_, select, union_all
from sqlalchemy.orm import Session

from backend.models import Associate, AssociateQrCredentialEvent, GateTransaction

PERIODS = ("week", "month", "year")
ASSOCIATE_PERSON_TYPES = ("ASSOCIATE", "WORKER")
STATUS_FILTERS = ("active", "inactive", "all")
VIEW_FILTERS = ("all", "below_target", "perfect", "with_no_entry")
SORTS = ("name", "rate_asc", "rate_desc")
TARGET_RATE = 90.0
MIN_YEAR, MAX_YEAR = 2000, 2100
MAX_PAGE_SIZE = 100
MAX_QUERY_LENGTH = 80

PRESENT = "present"
NO_ENTRY = "no_entry"
PENDING = "pending"
NOT_JOINED = "not_joined"
FUTURE = "future"
NOT_TRACKED = "not_tracked"

MONTH_ABBR = [calendar.month_abbr[m] for m in range(1, 13)]


class AttendanceParameterError(ValueError):
    """An invalid period, date or filter supplied by the client."""


# --------------------------------------------------------------------------- #
# Periods
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Period:
    kind: str
    anchor: date
    start: date
    end: date

    @property
    def days(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range((self.end - self.start).days + 1)]

    def previous(self) -> "Period":
        return period_for(self.kind, self._shift(-1))

    def next(self) -> "Period":
        return period_for(self.kind, self._shift(1))

    def _shift(self, step: int) -> date:
        if self.kind == "week":
            return self.start + timedelta(days=7 * step)
        if self.kind == "month":
            month_index = self.start.year * 12 + self.start.month - 1 + step
            return date(month_index // 12, month_index % 12 + 1, 1)
        return date(self.start.year + step, 1, 1)

    @property
    def label(self) -> str:
        if self.kind == "week":
            if self.start.year == self.end.year:
                return f"{self.start:%b} {self.start.day} – {self.end:%b} {self.end.day}, {self.end.year}"
            return (
                f"{self.start:%b} {self.start.day}, {self.start.year} – {self.end:%b} {self.end.day}, {self.end.year}"
            )
        if self.kind == "month":
            return f"{self.start:%B %Y}"
        return str(self.start.year)

    @property
    def comparison_label(self) -> str:
        return {"week": "vs last week", "month": "vs last month", "year": "vs last year"}[self.kind]


def period_for(kind: str, anchor: date) -> Period:
    if kind == "week":
        start = anchor - timedelta(days=anchor.weekday())  # Monday
        return Period(kind, anchor, start, start + timedelta(days=6))
    if kind == "month":
        last = calendar.monthrange(anchor.year, anchor.month)[1]
        return Period(kind, anchor, date(anchor.year, anchor.month, 1), date(anchor.year, anchor.month, last))
    if kind == "year":
        return Period(kind, anchor, date(anchor.year, 1, 1), date(anchor.year, 12, 31))
    raise AttendanceParameterError("Period must be week, month or year.")


def resolve_period(kind: str | None, anchor_text: str | None, today: date) -> Period:
    """Validate client parameters and return the requested period."""
    kind = (kind or "week").strip().lower()
    if kind not in PERIODS:
        raise AttendanceParameterError("Period must be week, month or year.")
    raw = (anchor_text or "").strip()
    if raw:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            raise AttendanceParameterError("Date must use the YYYY-MM-DD format.")
        try:
            anchor = date.fromisoformat(raw)
        except ValueError as exc:
            raise AttendanceParameterError("Date must use the YYYY-MM-DD format.") from exc
    else:
        anchor = today
    if not MIN_YEAR <= anchor.year <= MAX_YEAR:
        raise AttendanceParameterError(f"Date must be between {MIN_YEAR} and {MAX_YEAR}.")
    return period_for(kind, anchor)


def validate_filters(*, status: str | None, view: str | None, sort: str | None, q: str | None) -> dict:
    status = (status or "active").strip().lower()
    view = (view or "all").strip().lower()
    sort = (sort or "name").strip().lower()
    if status not in STATUS_FILTERS:
        raise AttendanceParameterError("Status must be active, inactive or all.")
    if view not in VIEW_FILTERS:
        raise AttendanceParameterError("Unknown attendance filter.")
    if sort not in SORTS:
        raise AttendanceParameterError("Unknown sort order.")
    return {"status": status, "view": view, "sort": sort, "q": (q or "").strip()[:MAX_QUERY_LENGTH]}


# --------------------------------------------------------------------------- #
# SQL building blocks
# --------------------------------------------------------------------------- #
def _identity_map():
    """Every current and retired public Associate ID mapped to the associate primary key.

    Same mapping as ``backend.services.system_exit._identity_map``; duplicated
    here because that helper is private to the System Exit module.
    """
    public_ids = union_all(
        select(Associate.associate_id.label("public_id"), Associate.id.label("associate_pk")),
        select(
            AssociateQrCredentialEvent.previous_associate_id.label("public_id"),
            AssociateQrCredentialEvent.associate_id.label("associate_pk"),
        ).where(AssociateQrCredentialEvent.previous_associate_id.is_not(None)),
    ).subquery("attendance_public_ids")
    # Exclude reused/ambiguous IDs rather than assigning one scan to multiple
    # associates when historical credential data is inconsistent.
    return (
        select(
            public_ids.c.public_id,
            func.min(public_ids.c.associate_pk).label("associate_pk"),
        )
        .group_by(public_ids.c.public_id)
        .having(func.count(func.distinct(public_ids.c.associate_pk)) == 1)
        .subquery("attendance_identity")
    )


def _entry_filters(start: date, end: date):
    return (
        GateTransaction.event_date >= start,
        GateTransaction.event_date <= end,
        GateTransaction.event_type == "ENTRY",
        GateTransaction.validation_result == "ACCEPTED",
        GateTransaction.person_type.in_(ASSOCIATE_PERSON_TYPES),
    )


def _joined_entries(identity, *columns):
    return (
        select(*columns)
        .select_from(GateTransaction)
        .join(identity, GateTransaction.person_id == identity.c.public_id)
        .join(Associate, Associate.id == identity.c.associate_pk)
    )


def _month_expr(db: Session):
    if db.get_bind().dialect.name == "sqlite":
        return cast(func.strftime("%m", GateTransaction.event_date), Integer)
    return cast(extract("month", GateTransaction.event_date), Integer)


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _completed_end(end: date, today: date) -> date:
    return min(end, today - timedelta(days=1))


def _pct(part: float, whole: float) -> float | None:
    return round(part * 100.0 / whole, 1) if whole else None


# --------------------------------------------------------------------------- #
# Roster and daily aggregates (active associates)
# --------------------------------------------------------------------------- #
class _Roster:
    """Count of currently Active associates who had joined by a given date."""

    def __init__(self, db: Session, start: date, end: date):
        self.base = (
            db.scalar(
                select(func.count(Associate.id)).where(Associate.status == "Active", Associate.joining_date < start)
            )
            or 0
        )
        self.increments = dict(
            db.execute(
                select(Associate.joining_date, func.count(Associate.id))
                .where(Associate.status == "Active", Associate.joining_date >= start, Associate.joining_date <= end)
                .group_by(Associate.joining_date)
            ).all()
        )
        self.start = start
        self._cache: dict[date, int] = {}
        running = self.base
        day = start
        while day <= end:
            running += self.increments.get(day, 0)
            self._cache[day] = running
            day += timedelta(days=1)

    def on(self, day: date) -> int:
        return self._cache[day]


def _daily_presence(db: Session, start: date, end: date) -> dict[date, tuple[int, int]]:
    """{business_date: (present_active_associates, present_before_joining_date)}."""
    identity = _identity_map()
    pk = identity.c.associate_pk
    stmt = (
        _joined_entries(
            identity,
            GateTransaction.event_date,
            func.count(func.distinct(pk)),
            func.count(func.distinct(case((GateTransaction.event_date < Associate.joining_date, pk), else_=None))),
        )
        .where(*_entry_filters(start, end), Associate.status == "Active")
        .group_by(GateTransaction.event_date)
    )
    return {row[0]: (int(row[1]), int(row[2])) for row in db.execute(stmt).all()}


@dataclass
class _DayStat:
    day: date
    roster: int
    present: int
    expected: int
    state: str  # complete | in_progress | future


def _day_stats(db: Session, period: Period, today: date) -> list[_DayStat]:
    roster = _Roster(db, period.start, period.end)
    presence = _daily_presence(db, period.start, period.end)
    stats = []
    for day in period.days:
        present, early = presence.get(day, (0, 0))
        state = "future" if day > today else ("in_progress" if day == today else "complete")
        if state == "future":
            stats.append(_DayStat(day, roster.on(day), 0, 0, state))
            continue
        stats.append(_DayStat(day, roster.on(day), present, roster.on(day) + early, state))
    return stats


def _rate_totals(stats: Iterable[_DayStat]) -> tuple[int, int]:
    present = expected = 0
    for stat in stats:
        if stat.state == "complete":
            present += stat.present
            expected += stat.expected
    return present, expected


# --------------------------------------------------------------------------- #
# Overview (KPIs + trend)
# --------------------------------------------------------------------------- #
def _trend_item(key, label, sublabel, start, end, present, expected, state, days=1):
    no_entry = max(0, expected - present)
    divisor = days or 1
    return {
        "key": key,
        "label": label,
        "sublabel": sublabel,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "state": state,
        "present": round(present / divisor) if state != "future" else None,
        "no_entry": round(no_entry / divisor) if state != "future" else None,
        "expected": round(expected / divisor) if state != "future" else None,
        "present_pct": _pct(present, expected) if state != "future" else None,
        "no_entry_pct": _pct(no_entry, expected) if state != "future" else None,
        "rate": _pct(present, expected) if state != "future" else None,
        "days_counted": days if state != "future" else 0,
    }


def _trend(period: Period, stats: list[_DayStat]) -> dict:
    if period.kind in ("week", "month"):
        items = [
            _trend_item(
                s.day.isoformat(),
                s.day.strftime("%a") if period.kind == "week" else str(s.day.day),
                f"{s.day:%b} {s.day.day}",
                s.day,
                s.day,
                s.present,
                s.expected,
                s.state,
            )
            for s in stats
        ]
        return {"granularity": "day", "value_basis": "associates", "items": items}

    items = []
    for month in range(1, 13):
        month_stats = [s for s in stats if s.day.month == month]
        complete = [s for s in month_stats if s.state == "complete"]
        start, end = month_stats[0].day, month_stats[-1].day
        if complete:
            state = "complete" if all(s.state == "complete" for s in month_stats) else "in_progress"
            present, expected = _rate_totals(complete)
            items.append(
                _trend_item(
                    f"{period.start.year}-{month:02d}",
                    MONTH_ABBR[month - 1],
                    f"{start:%B}",
                    start,
                    end,
                    present,
                    expected,
                    state,
                    days=len(complete),
                )
            )
        elif any(s.state == "in_progress" for s in month_stats):
            today_stat = next(s for s in month_stats if s.state == "in_progress")
            items.append(
                _trend_item(
                    f"{period.start.year}-{month:02d}",
                    MONTH_ABBR[month - 1],
                    f"{start:%B}",
                    start,
                    end,
                    today_stat.present,
                    today_stat.expected,
                    "in_progress",
                )
            )
        else:
            items.append(
                _trend_item(
                    f"{period.start.year}-{month:02d}", MONTH_ABBR[month - 1], f"{start:%B}", start, end, 0, 0, "future"
                )
            )
    return {"granularity": "month", "value_basis": "average_per_day", "items": items}


def _change_pct(current, previous):
    if current is None or previous in (None, 0):
        return None
    return round((current - previous) * 100.0 / previous, 1)


def _change_pp(current, previous):
    if current is None or previous is None:
        return None
    return round(current - previous, 1)


def build_overview(db: Session, period: Period, today: date) -> dict:
    stats = _day_stats(db, period, today)
    previous = period.previous()
    all_previous_stats = _day_stats(db, previous, today)
    previous_stats = all_previous_stats

    # Compare equivalent elapsed dates while the selected period is ongoing.
    # This avoids measuring a partial week/month/year against a full period.
    comparison_label = period.comparison_label
    previous_total_day = min(previous.end, today)
    if period.start <= today <= period.end:
        elapsed_days = (today - period.start).days
        previous_cutoff = previous.start + timedelta(days=max(0, elapsed_days - 1))
        previous_stats = [s for s in all_previous_stats if elapsed_days and s.day <= previous_cutoff]
        previous_total_day = min(previous.end, previous.start + timedelta(days=elapsed_days))
        comparison_label = f"vs same elapsed dates last {period.kind}"

    present, expected = _rate_totals(stats)
    prev_present, prev_expected = _rate_totals(previous_stats)
    rate = _pct(present, expected)
    prev_rate = _pct(prev_present, prev_expected)

    def roster_at(p: Period, p_stats: list[_DayStat], day: date | None = None):
        if p.start > today:
            return None
        ref = min(p.end, today) if day is None else day
        return next(s.roster for s in p_stats if s.day == ref)

    total = roster_at(period, stats)
    prev_total = roster_at(previous, all_previous_stats, previous_total_day)
    next_period = period.next()
    completed_days = sum(1 for s in stats if s.state == "complete")
    return {
        "period": {
            "kind": period.kind,
            "anchor": period.anchor.isoformat(),
            "start": period.start.isoformat(),
            "end": period.end.isoformat(),
            "label": period.label,
            "comparison_label": comparison_label,
            "previous_anchor": previous.start.isoformat(),
            "next_anchor": next_period.start.isoformat(),
            "has_next": next_period.start <= today,
            "is_current": period.start <= today <= period.end,
            "completed_days": completed_days,
        },
        "business_today": today.isoformat(),
        "target_rate": TARGET_RATE,
        "kpis": {
            "total_associates": {
                "value": total,
                "previous": prev_total,
                "change_pct": _change_pct(total, prev_total),
                "basis": "Currently active associates who had joined by the end of the period (or today).",
            },
            "attendance_rate": {
                "value": rate,
                "previous": prev_rate,
                "change_pp": _change_pp(rate, prev_rate),
                "present_days": present,
                "expected_days": expected,
                "no_entry_days": max(0, expected - present),
                "basis": "Associate-days with an accepted ENTRY ÷ expected associate-days (completed business days).",
            },
        },
        "trend": _trend(period, stats),
    }


def contractor_options(db: Session) -> list[str]:
    return [
        row[0]
        for row in db.execute(select(Associate.contractor_name).distinct().order_by(Associate.contractor_name)).all()
        if row[0]
    ]


# --------------------------------------------------------------------------- #
# Associate-wise attendance
# --------------------------------------------------------------------------- #
def _associate_totals(db: Session, period: Period, today: date) -> dict[int, tuple[int, int, int]]:
    """{associate_pk: (present_completed_days, present_before_joining_completed, present_all_days)}."""
    identity = _identity_map()
    completed_end = _completed_end(period.end, today)
    event_date = GateTransaction.event_date
    in_completed = event_date <= completed_end
    stmt = (
        _joined_entries(
            identity,
            identity.c.associate_pk,
            func.count(func.distinct(case((in_completed, event_date), else_=None))),
            func.count(
                func.distinct(case((and_(in_completed, event_date < Associate.joining_date), event_date), else_=None))
            ),
            func.count(func.distinct(event_date)),
        )
        .where(*_entry_filters(period.start, period.end))
        .group_by(identity.c.associate_pk)
    )
    return {int(r[0]): (int(r[1]), int(r[2]), int(r[3])) for r in db.execute(stmt).all()}


def _present_dates(db: Session, period: Period, associate_pks: list[int] | None) -> dict[int, set[date]]:
    identity = _identity_map()
    stmt = (
        _joined_entries(identity, identity.c.associate_pk, GateTransaction.event_date)
        .where(*_entry_filters(period.start, period.end))
        .distinct()
    )
    if associate_pks is not None:
        if not associate_pks:
            return {}
        stmt = stmt.where(identity.c.associate_pk.in_(associate_pks))
    result: dict[int, set[date]] = {}
    for pk, day in db.execute(stmt).all():
        result.setdefault(int(pk), set()).add(day)
    return result


def _monthly_presence(db: Session, period: Period, today: date, associate_pks: list[int] | None):
    """{(associate_pk, month): (present_completed, present_before_joining_completed, present_all)}."""
    identity = _identity_map()
    completed_end = _completed_end(period.end, today)
    event_date = GateTransaction.event_date
    in_completed = event_date <= completed_end
    month = _month_expr(db)
    stmt = (
        _joined_entries(
            identity,
            identity.c.associate_pk,
            month,
            func.count(func.distinct(case((in_completed, event_date), else_=None))),
            func.count(
                func.distinct(case((and_(in_completed, event_date < Associate.joining_date), event_date), else_=None))
            ),
            func.count(func.distinct(event_date)),
        )
        .where(*_entry_filters(period.start, period.end))
        .group_by(identity.c.associate_pk, month)
    )
    if associate_pks is not None:
        if not associate_pks:
            return {}
        stmt = stmt.where(identity.c.associate_pk.in_(associate_pks))
    return {(int(r[0]), int(r[1])): (int(r[2]), int(r[3]), int(r[4])) for r in db.execute(stmt).all()}


def _expected_days(start: date, end: date, today: date, joining: date, early_present: int) -> int:
    completed_end = _completed_end(end, today)
    eligible_start = max(start, joining)
    base = (completed_end - eligible_start).days + 1 if completed_end >= eligible_start else 0
    return base + early_present


def day_status(day: date, today: date, joining: date, active: bool, present: bool) -> str:
    if present:
        return PRESENT
    if day > today:
        return FUTURE
    if day < joining:
        return NOT_JOINED
    if not active:
        return NOT_TRACKED
    if day == today:
        return PENDING
    return NO_ENTRY


def columns_for(period: Period) -> list[dict]:
    if period.kind == "year":
        return [
            {"key": f"{period.start.year}-{m:02d}", "label": MONTH_ABBR[m - 1], "sublabel": str(period.start.year)}
            for m in range(1, 13)
        ]
    return [
        {
            "key": d.isoformat(),
            "label": d.strftime("%a") if period.kind == "week" else str(d.day),
            "sublabel": f"{d:%b} {d.day}",
        }
        for d in period.days
    ]


def _filtered_associates(db: Session, filters: dict, contractor: str):
    stmt = select(
        Associate.id,
        Associate.associate_id,
        Associate.associate_no,
        Associate.name,
        Associate.contractor_name,
        Associate.status,
        Associate.joining_date,
    )
    if filters["status"] == "active":
        stmt = stmt.where(Associate.status == "Active")
    elif filters["status"] == "inactive":
        stmt = stmt.where(Associate.status == "Inactive")
    if contractor:
        stmt = stmt.where(Associate.contractor_name == contractor)
    if filters["q"]:
        pattern = _like(filters["q"])
        retired = select(AssociateQrCredentialEvent.associate_id).where(
            AssociateQrCredentialEvent.previous_associate_id.ilike(pattern, escape="\\")
        )
        stmt = stmt.where(
            or_(
                Associate.name.ilike(pattern, escape="\\"),
                Associate.associate_no.ilike(pattern, escape="\\"),
                Associate.associate_id.ilike(pattern, escape="\\"),
                Associate.id.in_(retired),
            )
        )
    return db.execute(stmt.order_by(Associate.name.asc(), Associate.id.asc())).all()


def _summaries(db: Session, period: Period, today: date, filters: dict, contractor: str) -> list[dict]:
    totals = _associate_totals(db, period, today)
    rows = []
    for a in _filtered_associates(db, filters, contractor):
        present_completed, early, present_all = totals.get(a.id, (0, 0, 0))
        if a.joining_date > period.end and present_all == 0:
            continue  # joined after this period and never scanned in it
        active = a.status == "Active"
        if active:
            expected = _expected_days(period.start, period.end, today, a.joining_date, early)
            no_entry = max(0, expected - present_completed)
            rate = _pct(present_completed, expected)
        else:
            expected = no_entry = rate = None
        rows.append(
            {
                "pk": a.id,
                "associate_id": a.associate_id,
                "associate_no": a.associate_no,
                "name": a.name,
                "contractor_name": a.contractor_name,
                "status": a.status,
                "joining_date": a.joining_date,
                "photo_url": f"/api/associates/{a.associate_id}/photo",
                "present_days": present_completed,
                "present_including_today": present_all,
                "no_entry_days": no_entry,
                "expected_days": expected,
                "rate": rate,
            }
        )
    view = filters["view"]
    if view == "below_target":
        rows = [r for r in rows if r["rate"] is not None and r["rate"] < TARGET_RATE]
    elif view == "perfect":
        rows = [r for r in rows if r["rate"] == 100.0]
    elif view == "with_no_entry":
        rows = [r for r in rows if (r["no_entry_days"] or 0) > 0]
    if filters["sort"] != "name":
        reverse = filters["sort"] == "rate_desc"
        rated = sorted(
            [r for r in rows if r["rate"] is not None], key=lambda r: (r["rate"], r["name"]), reverse=reverse
        )
        rows = rated + [r for r in rows if r["rate"] is None]
    return rows


def _attach_cells(db: Session, period: Period, today: date, rows: list[dict], *, scoped: bool) -> None:
    pks = [r["pk"] for r in rows] if scoped else None
    if period.kind == "year":
        monthly = _monthly_presence(db, period, today, pks)
        for r in rows:
            active = r["status"] == "Active"
            cells = []
            for m in range(1, 13):
                m_start = date(period.start.year, m, 1)
                m_end = date(period.start.year, m, calendar.monthrange(period.start.year, m)[1])
                present_completed, early, present_all = monthly.get((r["pk"], m), (0, 0, 0))
                if m_start > today:
                    cells.append({"key": f"{period.start.year}-{m:02d}", "status": FUTURE})
                    continue
                if m_end < r["joining_date"] and present_all == 0:
                    cells.append({"key": f"{period.start.year}-{m:02d}", "status": NOT_JOINED})
                    continue
                expected = _expected_days(m_start, m_end, today, r["joining_date"], early) if active else None
                rate = _pct(present_completed, expected) if active else None
                cells.append(
                    {
                        "key": f"{period.start.year}-{m:02d}",
                        "status": "rate" if rate is not None else (NOT_TRACKED if not active else PENDING),
                        "rate": rate,
                        "present_days": present_completed if active else present_all,
                        "expected_days": expected,
                    }
                )
            r["cells"] = cells
        return
    present = _present_dates(db, period, pks)
    for r in rows:
        dates = present.get(r["pk"], set())
        active = r["status"] == "Active"
        r["cells"] = [
            {"key": d.isoformat(), "status": day_status(d, today, r["joining_date"], active, d in dates)}
            for d in period.days
        ]


def _public_row(r: dict, serial: int) -> dict:
    out = {k: v for k, v in r.items() if k not in ("pk", "joining_date")}
    out["serial"] = serial
    out["joining_date"] = r["joining_date"].isoformat()
    return out


def associate_attendance(
    db: Session, period: Period, today: date, *, filters: dict, contractor: str = "", page: int = 1, page_size: int = 25
) -> dict:
    page = int(page)
    page_size = int(page_size)
    if page < 1:
        raise AttendanceParameterError("Page must be at least 1.")
    if not 1 <= page_size <= MAX_PAGE_SIZE:
        raise AttendanceParameterError(f"Page size must be between 1 and {MAX_PAGE_SIZE}.")
    rows = _summaries(db, period, today, filters, contractor)
    total = len(rows)
    offset = (page - 1) * page_size
    page_rows = rows[offset : offset + page_size]
    _attach_cells(db, period, today, page_rows, scoped=True)
    return {
        "period": {
            "kind": period.kind,
            "start": period.start.isoformat(),
            "end": period.end.isoformat(),
            "label": period.label,
        },
        "columns": columns_for(period),
        "items": [_public_row(r, offset + index) for index, r in enumerate(page_rows, start=1)],
        "page": page,
        "page_size": page_size,
        "total": total,
        "target_rate": TARGET_RATE,
    }


# --------------------------------------------------------------------------- #
# CSV export
# --------------------------------------------------------------------------- #
_CELL_TEXT = {PRESENT: "P", NO_ENTRY: "NE", PENDING: "Pending", NOT_JOINED: "-", FUTURE: "", NOT_TRACKED: "n/t"}


def _safe_csv(value):
    """Neutralise spreadsheet formula injection in exported text."""
    if isinstance(value, str) and value.lstrip(" \t\r\n")[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def export_rows(
    db: Session, period: Period, today: date, *, filters: dict, contractor: str = "", kind: str = "table"
) -> tuple[str, list[list]]:
    if kind not in ("table", "report"):
        raise AttendanceParameterError("Export kind must be table or report.")
    rows = _summaries(db, period, today, filters, contractor)
    _attach_cells(db, period, today, rows, scoped=False)
    columns = columns_for(period)
    out: list[list] = []
    if kind == "report":
        overview = build_overview(db, period, today)
        k = overview["kpis"]
        comparison_label = overview["period"]["comparison_label"]
        out += [
            ["Workforce360 Attendance Report"],
            ["Period", period.label, f"{period.start.isoformat()} to {period.end.isoformat()}"],
            ["Business date of report", today.isoformat()],
            [
                "Total active associates",
                k["total_associates"]["value"],
                f"change {k['total_associates']['change_pct']}% {comparison_label}",
            ],
            [
                "Attendance rate %",
                k["attendance_rate"]["value"],
                f"change {k['attendance_rate']['change_pp']} pp {comparison_label}",
            ],
            ["Present associate-days", k["attendance_rate"]["present_days"]],
            ["No-entry associate-days", k["attendance_rate"]["no_entry_days"]],
            [
                "Basis",
                "Accepted ENTRY gate transactions per business date. No Entry Recorded is not a confirmed "
                "absence (no shift, holiday or leave data). Completed business days only.",
            ],
            [],
            ["Trend", "Present", "No Entry Recorded", "Expected", "Attendance %", "State"],
        ]
        for item in overview["trend"]["items"]:
            out.append(
                [
                    item["sublabel"] if period.kind == "year" else item["key"],
                    item["present"],
                    item["no_entry"],
                    item["expected"],
                    item["rate"],
                    item["state"],
                ]
            )
        out.append([])
    header = ["#", "Associate No.", "Associate ID", "Name", "Contractor", "Status"]
    header += [f"{c['label']} {c['sublabel']}" if period.kind != "year" else c["label"] for c in columns]
    header += ["Present days", "No entry days", "Expected days", "Attendance %"]
    out.append(header)
    for index, r in enumerate(rows, start=1):
        line = [index, r["associate_no"], r["associate_id"], r["name"], r["contractor_name"], r["status"]]
        for cell in r["cells"]:
            if period.kind == "year":
                line.append(cell.get("rate") if cell["status"] == "rate" else _CELL_TEXT.get(cell["status"], ""))
            else:
                line.append(_CELL_TEXT[cell["status"]])
        line += [r["present_days"], r["no_entry_days"], r["expected_days"], r["rate"]]
        out.append([_safe_csv(v) for v in line])
    filename = f"attendance-{kind}-{period.kind}-{period.start.isoformat()}-{period.end.isoformat()}.csv"
    return filename, out
