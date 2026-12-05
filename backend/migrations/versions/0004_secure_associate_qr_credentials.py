"""Add revocable hashed associate QR credentials and Aadhaar candidate indexes.

Existing cards remain valid as LEGACY credentials until an administrator
regenerates or revokes them. New registrations receive version 1 random tokens.
"""

from alembic import op
import sqlalchemy as sa

revision = "0004_secure_associate_qr_credentials"
down_revision = "0003_gate_report_presence_index"
branch_labels = None
depends_on = None


def _tables(bind):
    return set(sa.inspect(bind).get_table_names())


def _columns(bind, table):
    return {column["name"] for column in sa.inspect(bind).get_columns(table)}


def _add_column(bind, table, name, column):
    if table in _tables(bind) and name not in _columns(bind, table):
        op.add_column(table, column)


def upgrade():
    bind = op.get_bind()
    if "workers" in _tables(bind):
        _add_column(bind, "workers", "qr_token_hash", sa.Column("qr_token_hash", sa.String(64), nullable=True))
        _add_column(
            bind, "workers", "qr_token_encrypted", sa.Column("qr_token_encrypted", sa.String(512), nullable=True)
        )
        _add_column(
            bind,
            "workers",
            "qr_credential_version",
            sa.Column("qr_credential_version", sa.Integer(), nullable=False, server_default="1"),
        )
        _add_column(
            bind,
            "workers",
            "qr_credential_status",
            sa.Column("qr_credential_status", sa.String(10), nullable=False, server_default="LEGACY"),
        )
        worker_columns = _columns(bind, "workers")
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes("workers")}
        if "qr_token_hash" in worker_columns and "uq_workers_qr_token_hash" not in indexes:
            op.create_index("uq_workers_qr_token_hash", "workers", ["qr_token_hash"], unique=True)
        if "aadhaar_last4" in worker_columns and "ix_workers_aadhaar_last4" not in indexes:
            op.create_index("ix_workers_aadhaar_last4", "workers", ["aadhaar_last4"])
    if "visitors" in _tables(bind):
        visitor_columns = _columns(bind, "visitors")
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes("visitors")}
        if {"status", "aadhaar_last4"} <= visitor_columns and "ix_visitors_status_aadhaar_last4" not in indexes:
            op.create_index("ix_visitors_status_aadhaar_last4", "visitors", ["status", "aadhaar_last4"])

    if "associate_qr_credential_events" not in _tables(bind):
        op.create_table(
            "associate_qr_credential_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("associate_id", sa.Integer(), sa.ForeignKey("workers.id", ondelete="CASCADE"), nullable=False),
            sa.Column("operator_id", sa.Integer(), sa.ForeignKey("admins.id"), nullable=True),
            sa.Column("action", sa.String(12), nullable=False),
            sa.Column("credential_version", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_associate_qr_events_associate_created", "associate_qr_credential_events", ["associate_id", "created_at"]
        )


def downgrade():
    bind = op.get_bind()
    tables = _tables(bind)
    if "associate_qr_credential_events" in tables:
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes("associate_qr_credential_events")}
        if "ix_associate_qr_events_associate_created" in indexes:
            op.drop_index("ix_associate_qr_events_associate_created", table_name="associate_qr_credential_events")
        op.drop_table("associate_qr_credential_events")
    if "workers" in tables:
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes("workers")}
        for index in ("uq_workers_qr_token_hash", "ix_workers_aadhaar_last4"):
            if index in indexes:
                op.drop_index(index, table_name="workers")
        columns = _columns(bind, "workers")
        for column in ("qr_credential_status", "qr_credential_version", "qr_token_encrypted", "qr_token_hash"):
            if column in columns:
                op.drop_column("workers", column)
    if "visitors" in tables:
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes("visitors")}
        if "ix_visitors_status_aadhaar_last4" in indexes:
            op.drop_index("ix_visitors_status_aadhaar_last4", table_name="visitors")
