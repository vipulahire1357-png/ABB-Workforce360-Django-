"""Index accepted person events in the order used by the gate presence window."""

from alembic import op
import sqlalchemy as sa

revision = "0003_gate_report_presence_index"
down_revision = "0002_chronological_listing_indexes"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "gate_transactions" not in sa.inspect(bind).get_table_names():
        return
    columns = {column["name"] for column in sa.inspect(bind).get_columns("gate_transactions")}
    if not {"person_type", "person_id", "scan_timestamp", "id", "validation_result", "event_type"}.issubset(columns):
        return
    existing = {index["name"] for index in sa.inspect(bind).get_indexes("gate_transactions")}
    if "ix_gate_presence_person_scan" not in existing:
        op.create_index(
            "ix_gate_presence_person_scan",
            "gate_transactions",
            ["person_type", "person_id", sa.text("scan_timestamp DESC"), sa.text("id DESC")],
            sqlite_where=sa.text("validation_result = 'ACCEPTED' AND event_type IN ('ENTRY', 'EXIT')"),
        )


def downgrade():
    bind = op.get_bind()
    if "gate_transactions" in sa.inspect(bind).get_table_names():
        existing = {index["name"] for index in sa.inspect(bind).get_indexes("gate_transactions")}
        if "ix_gate_presence_person_scan" in existing:
            op.drop_index("ix_gate_presence_person_scan", table_name="gate_transactions")
