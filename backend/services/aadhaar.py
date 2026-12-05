"""Safe full-number Aadhaar duplicate checks for existing encrypted records."""

from __future__ import annotations

import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.services.identity import decrypt_aadhaar

logger = logging.getLogger(__name__)


class AadhaarVerificationError(RuntimeError):
    """Raised when an existing candidate cannot be reliably checked."""


def normalize_aadhaar(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _decrypt_candidate(ciphertext: str | None) -> str:
    if not ciphertext:
        error = ValueError("Stored Aadhaar ciphertext or encryption key is unavailable")
        logger.error("Aadhaar duplicate verification failed (%s)", type(error).__name__)
        raise AadhaarVerificationError from error
    try:
        return normalize_aadhaar(decrypt_aadhaar(ciphertext))
    except Exception as exc:
        # Do not log ciphertext, plaintext, or the key. Fail closed so a broken
        # key rotation cannot silently allow a duplicate registration.
        logger.error("Aadhaar duplicate verification failed (%s)", type(exc).__name__)
        raise AadhaarVerificationError from exc


def has_duplicate_aadhaar(db: Session, model, value: str, *, exclude_id: int | None = None,
                          active_only: bool = False) -> bool:
    """Compare the full normalized number against only matching last-four candidates."""
    normalized = normalize_aadhaar(value)
    stmt = select(model.id, model.aadhaar_encrypted).where(model.aadhaar_last4 == normalized[-4:])
    if active_only:
        stmt = stmt.where(model.status == "Active")
    if exclude_id is not None:
        stmt = stmt.where(model.id != exclude_id)
    for _record_id, ciphertext in db.execute(stmt):
        if _decrypt_candidate(ciphertext) == normalized:
            return True
    return False
