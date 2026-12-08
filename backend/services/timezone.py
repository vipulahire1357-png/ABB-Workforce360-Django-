from datetime import date, datetime, time, timezone, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.config import settings


_IST_ALIASES = ("Asia/Kolkata", "Asia/Calcutta", "IST")
_IST_FIXED = timezone(timedelta(hours=5, minutes=30), name="IST")


class SiteTimezoneError(RuntimeError):
    """Configured site timezone could not be resolved."""


def site_tz():
    """Resolve the site timezone; only India aliases use a fixed-offset fallback."""
    name = (settings.site_timezone or "").strip()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        if name in _IST_ALIASES:
            return _IST_FIXED
        raise SiteTimezoneError(f"WIR_SITE_TIMEZONE={name!r} is not a valid IANA timezone") from exc


def validate_site_timezone() -> None:
    site_tz()



def now_local() -> datetime:
    """Current wall-clock datetime in the site timezone."""
    return datetime.now(site_tz())


def today_local() -> date:
    """Current business date in the site timezone."""
    return now_local().date()


def business_date_for(moment: datetime) -> date:
    """Return the gate business date, which rolls over at the configured hour."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=site_tz())
    return (moment - timedelta(hours=settings.system_exit_hour)).date()


def business_today() -> date:
    return business_date_for(now_local())


def business_day_end(day: date) -> datetime:
    """Site-local instant when a business day closes."""
    return datetime.combine(day + timedelta(days=1), time(hour=settings.system_exit_hour), tzinfo=site_tz())


def hour_label(hour: int) -> str:
    return f"{int(hour):02d}:00"


def minutes_elapsed(since: datetime) -> float:
    """Minutes elapsed since *since* (timezone-aware or assumed site tz)."""
    current = now_local()
    if since.tzinfo is None:
        since = since.replace(tzinfo=site_tz())
    return (current - since).total_seconds() / 60.0
