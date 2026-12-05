"""Transactionally re-encrypt stored Aadhaar values with the current primary key.

Set WIR_AADHAAR_ENCRYPTION_KEY to the new key and retain the old key(s) in
WIR_AADHAAR_ENCRYPTION_KEY_PREVIOUS before running this command.
"""

from __future__ import annotations

from cryptography.fernet import Fernet
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from backend.config import settings
from backend.db import SessionLocal
from backend.models import Associate, Visitor
from backend.services.identity import decrypt_aadhaar, encrypt_aadhaar


def rotate_records(db: Session, *, batch_size: int = 500) -> tuple[int, int]:
    if not settings.aadhaar_encryption_key:
        raise RuntimeError("WIR_AADHAAR_ENCRYPTION_KEY must contain the new primary key")
    primary = Fernet(settings.aadhaar_encryption_key.encode())
    rotated = skipped = 0
    for model in (Associate, Visitor):
        last_id = 0
        while True:
            rows = db.execute(
                select(model.id, model.aadhaar_encrypted)
                .where(model.id > last_id)
                .order_by(model.id)
                .limit(batch_size)
            ).all()
            if not rows:
                break
            for record_id, ciphertext in rows:
                last_id = record_id
                if not ciphertext:
                    skipped += 1
                    continue
                plaintext = decrypt_aadhaar(ciphertext)
                replacement = encrypt_aadhaar(plaintext)
                # Verify the new ciphertext before storing it; never log either value.
                if primary.decrypt(replacement.encode()).decode() != plaintext:
                    raise RuntimeError("Aadhaar key rotation verification failed")
                db.execute(update(model).where(model.id == record_id).values(aadhaar_encrypted=replacement))
                rotated += 1
    return rotated, skipped


def main() -> None:
    db = SessionLocal()
    try:
        db.execute(text("BEGIN IMMEDIATE"))
        rotated, skipped = rotate_records(db)
        db.commit()
        print(f"Aadhaar ciphertext re-encrypted: {rotated}; records without stored ciphertext: {skipped}")
    except Exception:
        db.rollback()
        raise RuntimeError("Aadhaar key rotation failed; no partial changes were committed") from None
    finally:
        db.close()


if __name__ == "__main__":
    main()
