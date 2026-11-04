import os
from django.apps import AppConfig


class WebappConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "webapp"

    def ready(self):
        # Run SQLAlchemy schema migration on startup (once per process).
        # The RUN_MAIN check avoids running twice under the auto-reloader.
        if os.environ.get("RUN_MAIN") == "true" or not os.environ.get("DJANGO_AUTORELOAD"):
            try:
                from backend.config import settings
                settings.validate_secrets()
                from backend.db import init_db
                init_db()
            except Exception as exc:
                import logging
                logging.getLogger(__name__).warning("init_db skipped: %s", exc)
