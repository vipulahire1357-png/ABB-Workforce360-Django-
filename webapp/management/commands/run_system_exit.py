from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Record idempotent System Exit transactions for ended business days."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report eligible entries without writing exits.")

    def handle(self, *args, **options):
        from backend.services.system_exit import run_due_system_exits
        from backend.config import settings

        if not settings.system_exit_enabled:
            self.stdout.write(self.style.WARNING("System Exit disabled by WIR_SYSTEM_EXIT_ENABLED=false"))
            return
        dry_run = options["dry_run"]
        count = run_due_system_exits(dry_run=dry_run)
        verb = "would be recorded" if dry_run else "recorded"
        self.stdout.write(self.style.SUCCESS(f"System exits {verb}: {count}"))
