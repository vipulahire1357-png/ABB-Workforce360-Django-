"""Database-backed, short cooldowns for repeated login failures."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256

from sqlalchemy import delete, select, text

from backend.config import settings
from backend.db import SessionLocal
from backend.models import LoginAttempt

WINDOW = timedelta(minutes=10)
COOLDOWN = timedelta(minutes=5)
USER_FAILURE_LIMIT = 10
SOURCE_FAILURE_LIMIT = 30


def _digest(kind: str, value: str) -> str:
    secret = (settings.session_secret or "local-development-throttle").encode()
    return sha256(secret + b":" + kind.encode() + b":" + value.encode("utf-8", "replace")).hexdigest()


def _buckets(username: str, remote_addr: str) -> tuple[str, str]:
    return (
        _digest("user", username.strip().casefold()),
        _digest("source", remote_addr or "unknown"),
    )


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def retry_after_seconds(username: str, remote_addr: str) -> int:
    """Return remaining cooldown, if either the account or source is throttled."""
    keys = _buckets(username, remote_addr)
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        rows = db.scalars(select(LoginAttempt).where(LoginAttempt.bucket_hash.in_(keys))).all()
        return max(
            (
                int((_as_utc(row.blocked_until) - now).total_seconds()) + 1
                for row in rows
                if row.blocked_until and _as_utc(row.blocked_until) > now
            ),
            default=0,
        )


def record_failure(username: str, remote_addr: str) -> int:
    """Record one failed attempt atomically and return the cooldown in seconds."""
    keys = _buckets(username, remote_addr)
    limits = (USER_FAILURE_LIMIT, SOURCE_FAILURE_LIMIT)
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        # SQLite serializes writers here, preventing parallel requests from losing counts.
        db.execute(text("BEGIN IMMEDIATE"))
        for key, limit in zip(keys, limits):
            row = db.get(LoginAttempt, key)
            if row is None:
                row = LoginAttempt(bucket_hash=key, failure_count=0, window_started_at=now)
                db.add(row)
            if row.blocked_until and _as_utc(row.blocked_until) > now:
                continue
            if row.blocked_until or now - _as_utc(row.window_started_at) >= WINDOW:
                row.failure_count = 0
                row.window_started_at = now
                row.blocked_until = None
            row.failure_count += 1
            if row.failure_count >= limit:
                row.blocked_until = now + COOLDOWN
        # Bounded housekeeping prevents stale hashes accumulating indefinitely.
        db.execute(
            delete(LoginAttempt)
            .where(LoginAttempt.window_started_at < now - timedelta(days=30))
            .execution_options(synchronize_session=False)
        )
        db.commit()
    return retry_after_seconds(username, remote_addr)


def clear_user_failures(username: str) -> None:
    key = _digest("user", username.strip().casefold())
    with SessionLocal() as db:
        db.execute(delete(LoginAttempt).where(LoginAttempt.bucket_hash == key))
        db.commit()
