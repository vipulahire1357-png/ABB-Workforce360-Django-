import hashlib, hmac, json, re
from cryptography.fernet import Fernet
from backend.config import settings

def new_associate_id(associate_no: str, aadhaar: str) -> str:
    """Generate a unique, stable Associate ID using HMAC-SHA256.
    
    The identifier is derived from the sequential associate number and the
    normalized Aadhaar number using a server-side secret key.  The raw
    Aadhaar is never exposed in the resulting identifier.
    """
    payload = json.dumps([associate_no, re.sub(r"\s", "", aadhaar)], ensure_ascii=True, separators=(",", ":")).encode()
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
