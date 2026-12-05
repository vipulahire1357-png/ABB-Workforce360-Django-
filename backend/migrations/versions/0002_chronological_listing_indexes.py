"""Index default chronological listing and common date-filter queries."""

from alembic import op
import sqlalchemy as sa

revision = "0002_chronological_listing_indexes"
down_revision = "0001_legacy_sqlite_baseline"
branch_labels = None
depends_on = None

INDEXES = (
    ("workers", "ix_workers_joining_date_id", ("joining_date", "id")),
    ("visitors", "ix_visitors_status_registration_id", ("status", "registration_timestamp", "id")),
    ("gate_transactions", "ix_gate_event_scan_id", ("event_date", "scan_timestamp", "id")),
    ("canteen_transactions", "ix_canteen_business_scan_id", ("business_date", "scan_timestamp", "id")),
)


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for table, name, columns in INDEXES:
        if table not in tables:
            continue
        columns_present = {column["name"] for column in inspector.get_columns(table)}
        if not set(columns).issubset(columns_present):
            continue
        existing = {item["name"] for item in inspector.get_indexes(table)}
        if name not in existing:
            op.create_index(name, table, list(columns))
            inspector.clear_cache()


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for table, name, _columns in reversed(INDEXES):
        if table in tables and name in {item["name"] for item in inspector.get_indexes(table)}:
            op.drop_index(name, table_name=table)
            inspector.clear_cache()
