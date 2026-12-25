import hashlib, hmac, json, re, secrets
import logging
from cryptography.fernet import Fernet, InvalidToken
from backend.config import settings
from backend.models import Associate, AssociateQrCredentialEvent, Visitor
from sqlalchemy import or_, select

logger = logging.getLogger(__name__)


def new_associate_id(associate_no: str, aadhaar: str, *, generation: int | None = None) -> str:
    """Generate a unique, stable Associate ID using HMAC-SHA256.

    The identifier is derived from the sequential associate number and the
    normalized Aadhaar number using a server-side secret key. The optional
    generation discriminator creates a fresh stable ID for a replacement;
    the raw Aadhaar is never exposed in the resulting identifier.
    """
    identity = [associate_no, re.sub(r"\s", "", aadhaar)]
    if generation is not None:
        identity.extend(("replacement", int(generation)))
    payload = json.dumps(identity, ensure_ascii=True, separators=(",", ":")).encode()
    digest = hmac.new(settings.effective_associate_secret.encode(), payload, hashlib.sha256).hexdigest()[:20].upper()
    return f"WFQ-{digest}"


# Backward-compatible alias
new_worker_id = new_associate_id


def new_visitor_id(visitor_no: str, aadhaar: str) -> str:
    """Generate a unique, stable Visitor ID using HMAC-SHA256."""
    secret = (settings.visitor_id_secret or settings.effective_associate_secret).encode()
    payload = json.dumps([visitor_no, re.sub(r"\s", "", aadhaar)], ensure_ascii=True, separators=(",", ":")).encode()
    digest = hmac.new(secret, payload, hashlib.sha256).hexdigest()[:20].upper()
    return f"VIS-{digest}"


def encrypt_aadhaar(value: str) -> str:
    if not settings.aadhaar_encryption_key:
        raise RuntimeError("Aadhaar encryption key is not configured")
    return Fernet(settings.aadhaar_encryption_key.encode()).encrypt(value.encode()).decode()


def decrypt_aadhaar(value: str | None) -> str:
    """Decrypt with the primary or explicitly retained previous rotation keys."""
    if not value:
        raise InvalidToken
    for key in settings.aadhaar_decryption_keys:
        try:
            return Fernet(key.encode()).decrypt(value.encode()).decode()
        except (InvalidToken, ValueError, UnicodeDecodeError):
            continue
    raise InvalidToken


def issue_associate_qr_token(version: int = 1) -> tuple[str, str, str]:
    """Create a versioned opaque QR token, with only hash/ciphertext persisted."""
    key = settings.effective_qr_encryption_key
    if not key:
        raise RuntimeError("WIR_QR_ENCRYPTION_KEY is not configured")
    token = f"WFQR{version}-{secrets.token_hex(32).upper()}"
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    encrypted = Fernet(key.encode()).encrypt(token.encode("ascii")).decode("ascii")
    return token, token_hash, encrypted


def decrypt_associate_qr_token(encrypted: str | None) -> str | None:
    key = settings.effective_qr_encryption_key
    if not encrypted or not key:
        return None
    try:
        token = Fernet(key.encode()).decrypt(encrypted.encode()).decode("ascii")
        if not re.fullmatch(r"WFQR[1-9][0-9]*-[A-F0-9]{64}", token):
            return None
        return token
    except Exception as exc:
        # Key rotation does not weaken scanner validation; an administrator can
        # regenerate a credential if an existing card needs to be reprinted.
        logger.error("Associate QR credential decryption failed (%s)", type(exc).__name__)
        return None


def resolve_associate_qr(db, qr_code: str) -> Associate | None:
    """Resolve secure credentials, retaining legacy printed cards until reissued."""
    normalized = qr_code.strip().upper()
    version_match = re.match(r"^WFQR([1-9][0-9]*)-", normalized)
    if version_match:
        try:
            token_hash = hashlib.sha256(normalized.encode("ascii")).hexdigest()
        except UnicodeEncodeError:
            return None
        return db.scalar(
            select(Associate).where(
                Associate.qr_token_hash == token_hash,
                Associate.qr_credential_status == "ACTIVE",
                Associate.qr_credential_version == int(version_match.group(1)),
            )
        )
    # Existing printed cards remain valid only for records not yet issued a new
    # credential. Rotation/revocation moves the status away from LEGACY.
    return db.scalar(
        select(Associate).where(
            Associate.associate_id == normalized,
            Associate.qr_credential_status == "LEGACY",
        )
    )


def associate_identity_ids(db, associate: Associate) -> set[str]:
    """Return current and retired public IDs for workflows tied to this associate."""
    retired_ids = db.scalars(
        select(AssociateQrCredentialEvent.previous_associate_id).where(
            AssociateQrCredentialEvent.associate_id == associate.id,
            AssociateQrCredentialEvent.previous_associate_id.is_not(None),
        )
    ).all()
    return {associate.associate_id, *retired_ids}


def resolve_manual_exit_identity(db, value: str):
    """Resolve a manual-exit identifier without weakening scanner QR validation.

    Returns ``(person, reason)``. A current Associate ID or Associate No. is a
    permitted operator lookup; a secure WFQR payload must still pass the normal
    active-token resolver. Visitors currently use their Visitor ID as QR payload.
    """
    normalized = re.sub(r"\s+", "", str(value or "")).upper()
    if not normalized:
        return None, "INVALID_ID"

    if re.match(r"^WFQR[1-9][0-9]*-", normalized):
        associate = resolve_associate_qr(db, normalized)
        return (associate, "") if associate else (None, "INVALID_ID")

    associates = db.scalars(
        select(Associate)
        .where(
            or_(
                Associate.associate_id == normalized,
                Associate.associate_no == normalized,
            )
        )
        .limit(2)
    ).all()
    visitor = db.scalar(select(Visitor).where(Visitor.visitor_id == normalized))
    retired_associate_pk = db.scalar(
        select(AssociateQrCredentialEvent.associate_id)
        .where(AssociateQrCredentialEvent.previous_associate_id == normalized)
        .limit(1)
    )
    if (
        len(associates) > 1
        or (associates and visitor)
        or (associates and retired_associate_pk is not None and retired_associate_pk != associates[0].id)
        or (visitor and retired_associate_pk is not None)
    ):
        return None, "AMBIGUOUS_ID"
    if associates:
        return associates[0], ""
    if visitor:
        return visitor, ""
    if retired_associate_pk is not None:
        return None, "RETIRED_ASSOCIATE_ID"
    return None, "INVALID_ID"


def safe_scanned_qr_reference(qr_code: str, *, associate_id: str | None = None) -> str:
    """Avoid persisting versioned bearer tokens in transaction history."""
    normalized = qr_code.strip().upper()
    if re.match(r"^WFQR[1-9][0-9]*-", normalized):
        if associate_id:
            return associate_id
        try:
            digest = hashlib.sha256(normalized.encode("ascii")).hexdigest()
        except UnicodeEncodeError:
            digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return f"TOKEN-SHA256:{digest}"
    return normalized


def unknown_qr_reference(qr_code: str) -> str:
    """Bound unknown input without retaining a potentially reusable credential."""
    normalized = qr_code.strip().upper()
    if re.fullmatch(r"(?:REF-[A-F0-9]{32}|TOKEN-SHA256:[A-F0-9]{64})", normalized):
        return normalized
    return "REF-" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32].upper()
