import os
from django.apps import AppConfig


class WebappConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "webapp"

    def ready(self):
        # Run SQLAlchemy schema migration on startup (once per process).
        # The RUN_MAIN check avoids running twice under the auto-reloader.
        if os.environ.get("RUN_MAIN") == "true" or not os.environ.get("DJANGO_AUTORELOAD"):
            import logging

            logger = logging.getLogger(__name__)
            try:
                from backend.config import settings

                settings.validate_gate_policy()
                from backend.services.timezone import validate_site_timezone

                validate_site_timezone()
                if settings.is_production:
                    settings.validate_production()
                    from backend.migrations.cli import check_database

                    check_database()
                else:
                    settings.validate_secrets()
                    from backend.db import init_db

                    init_db()
            except Exception as exc:
                logger.critical("Workforce360 startup initialization failed (%s)", type(exc).__name__)
                raise RuntimeError(
                    "Workforce360 startup initialization failed; check the operator configuration and database"
                ) from None
