from pathlib import Path
from urllib.parse import urlsplit
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WIR_", env_file=ROOT / ".env", extra="ignore")
    database_url: str = f"sqlite:///{ROOT / 'data' / 'wir.sqlite3'}"
    upload_dir: Path = ROOT / "data" / "uploads" / "associates"
    visitor_upload_dir: Path = ROOT / "data" / "uploads" / "visitors"
    logo_path: Path = ROOT / "assets" / "workforce360-logo.svg"
    font_dir: Path | None = None
    session_secret: str = ""
    environment: str = "development"
    debug: bool = False
    allowed_hosts: str = ""
    csrf_trusted_origins: str = ""
    secure_proxy_ssl_header: bool = False
    hsts_seconds: int = 31536000
    hsts_include_subdomains: bool = False
    backup_dir: Path | None = None
    backup_retention_days: int = 30
    associate_id_secret: str = ""
    visitor_id_secret: str = ""
    aadhaar_encryption_key: str = ""
    aadhaar_encryption_key_previous: str = ""
    qr_encryption_key: str = ""
    site_timezone: str = "Asia/Kolkata"
    system_exit_hour: int = 3
    manual_exit_associate_hour: int = 22
    manual_exit_visitor_hour: int = 20
    system_exit_enabled: bool = True
    cookie_secure: bool = False

    # Backward compatibility: accept old env var names
    worker_id_secret: str = ""

    @property
    def effective_associate_secret(self) -> str:
        """Return the associate ID secret, falling back to legacy worker_id_secret."""
        return self.associate_id_secret or self.worker_id_secret

    @property
    def effective_qr_encryption_key(self) -> str:
        # Existing development installs can reuse their Fernet key. Production
        # must configure a dedicated key so QR and Aadhaar keys rotate separately.
        return self.qr_encryption_key or ("" if self.is_production else self.aadhaar_encryption_key)

    @property
    def aadhaar_decryption_keys(self) -> tuple[str, ...]:
        previous = tuple(key.strip() for key in self.aadhaar_encryption_key_previous.split(",") if key.strip())
        return tuple(key for key in (self.aadhaar_encryption_key, *previous) if key)

    def validate_secrets(self):
        secret = self.effective_associate_secret
        for label, value in (
            ("WIR_SESSION_SECRET", self.session_secret),
            ("WIR_ASSOCIATE_ID_SECRET / WIR_WORKER_ID_SECRET", secret),
        ):
            if len(value.encode()) < 32 or value.startswith("replace-"):
                raise RuntimeError(f"{label} must be configured with at least 32 random bytes")
        for key in self.aadhaar_decryption_keys:
            from cryptography.fernet import Fernet

            try:
                Fernet(key.encode())
            except Exception as exc:
                label = (
                    "WIR_AADHAAR_ENCRYPTION_KEY"
                    if key == self.aadhaar_encryption_key
                    else "WIR_AADHAAR_ENCRYPTION_KEY_PREVIOUS"
                )
                raise RuntimeError(f"{label} must contain valid Fernet keys") from exc
        if self.aadhaar_encryption_key and self.aadhaar_encryption_key in self.aadhaar_decryption_keys[1:]:
            raise RuntimeError("WIR_AADHAAR_ENCRYPTION_KEY_PREVIOUS must not repeat the primary key")
        if self.qr_encryption_key:
            from cryptography.fernet import Fernet

            try:
                Fernet(self.qr_encryption_key.encode())
            except Exception as exc:
                raise RuntimeError("WIR_QR_ENCRYPTION_KEY must be a valid Fernet key") from exc

    def validate_gate_policy(self):
        hours = {
            "WIR_SYSTEM_EXIT_HOUR": self.system_exit_hour,
            "WIR_MANUAL_EXIT_ASSOCIATE_HOUR": self.manual_exit_associate_hour,
            "WIR_MANUAL_EXIT_VISITOR_HOUR": self.manual_exit_visitor_hour,
        }
        for label, value in hours.items():
            if isinstance(value, bool) or not 0 <= int(value) <= 23:
                raise RuntimeError(f"{label} must be a whole hour between 0 and 23")
        if self.manual_exit_associate_hour <= self.system_exit_hour:
            raise RuntimeError("WIR_MANUAL_EXIT_ASSOCIATE_HOUR must be later than WIR_SYSTEM_EXIT_HOUR")
        if self.manual_exit_visitor_hour <= self.system_exit_hour:
            raise RuntimeError("WIR_MANUAL_EXIT_VISITOR_HOUR must be later than WIR_SYSTEM_EXIT_HOUR")

    @property
    def is_production(self) -> bool:
        environment = self.environment.strip().lower()
        if environment not in {"development", "test", "production"}:
            raise RuntimeError("WIR_ENVIRONMENT must be development, test, or production")
        return environment == "production"

    def validate_production(self):
        self.validate_gate_policy()
        if not self.is_production:
            return
        self.validate_secrets()
        if not self.aadhaar_encryption_key:
            raise RuntimeError("WIR_AADHAAR_ENCRYPTION_KEY is required in production")
        if not self.qr_encryption_key:
            raise RuntimeError("WIR_QR_ENCRYPTION_KEY is required in production")
        hosts = [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]
        if not hosts or "*" in hosts:
            raise RuntimeError("WIR_ALLOWED_HOSTS must list the production host names")
        origins = [origin.strip() for origin in self.csrf_trusted_origins.split(",") if origin.strip()]
        if any(urlsplit(origin).scheme != "https" or not urlsplit(origin).netloc for origin in origins):
            raise RuntimeError("WIR_CSRF_TRUSTED_ORIGINS must contain HTTPS origins only in production")
        if self.debug is True:
            raise RuntimeError("WIR_DEBUG must be false in production")
        if not self.cookie_secure:
            raise RuntimeError("WIR_COOKIE_SECURE must be true in production")
        if self.hsts_seconds < 1:
            raise RuntimeError("WIR_HSTS_SECONDS must be greater than zero in production")


settings = Settings()
