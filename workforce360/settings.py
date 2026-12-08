"""Local Django settings; application records remain in the existing SQLite file."""

from sqlalchemy.engine import make_url
from backend.config import ROOT, settings as legacy_settings

legacy_settings.validate_production()

BASE_DIR = ROOT
if legacy_settings.is_production and not legacy_settings.session_secret:
    raise RuntimeError("WIR_SESSION_SECRET is required in production")
SECRET_KEY = legacy_settings.session_secret or (
    "" if legacy_settings.is_production else "development-only-secret-configure-WIR_SESSION_SECRET"
)
DEBUG = legacy_settings.debug
ALLOWED_HOSTS = (
    [host.strip() for host in legacy_settings.allowed_hosts.split(",") if host.strip()]
    if legacy_settings.allowed_hosts
    else ["127.0.0.1", "localhost"]
)
CSRF_TRUSTED_ORIGINS = [origin.strip() for origin in legacy_settings.csrf_trusted_origins.split(",") if origin.strip()]
ROOT_URLCONF = "workforce360.urls"
WSGI_APPLICATION = "workforce360.wsgi.application"
INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "webapp",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.csrf",
            ]
        },
    }
]
DATABASES = {
    "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": str(make_url(legacy_settings.database_url).database)}
}
LANGUAGE_CODE = "en-us"
TIME_ZONE = legacy_settings.site_timezone
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Strict"
SESSION_COOKIE_SECURE = legacy_settings.cookie_secure or legacy_settings.is_production
SESSION_COOKIE_AGE = 8 * 60 * 60
# Session contents are only operator id/name/role; signed cookies avoid adding
# framework session tables to the pre-existing Workforce360 SQLite schema.
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Strict"
CSRF_COOKIE_SECURE = legacy_settings.cookie_secure or legacy_settings.is_production
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_SSL_REDIRECT = legacy_settings.is_production
SECURE_HSTS_SECONDS = legacy_settings.hsts_seconds if legacy_settings.is_production else 0
# HSTS affects subdomains only when the operator confirms they all use HTTPS.
SECURE_HSTS_INCLUDE_SUBDOMAINS = legacy_settings.hsts_include_subdomains if legacy_settings.is_production else False
SECURE_HSTS_PRELOAD = False
if legacy_settings.is_production and legacy_settings.secure_proxy_ssl_header:
    # Enable only behind a trusted proxy that strips incoming forwarded headers.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
MEDIA_ROOT = legacy_settings.upload_dir.parent
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"workforce_json": {"()": "backend.logging_config.JsonFormatter"}},
    "handlers": {
        "workforce_console": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
            "formatter": "workforce_json",
        }
    },
    "loggers": {
        "webapp.views": {"handlers": ["workforce_console"], "level": "INFO", "propagate": False},
        "webapp.apps": {"handlers": ["workforce_console"], "level": "INFO", "propagate": False},
        "backend.services.aadhaar": {"handlers": ["workforce_console"], "level": "INFO", "propagate": False},
        "backend.services.identity": {"handlers": ["workforce_console"], "level": "INFO", "propagate": False},
        "backend.services.system_exit": {"handlers": ["workforce_console"], "level": "INFO", "propagate": False},
    },
}
