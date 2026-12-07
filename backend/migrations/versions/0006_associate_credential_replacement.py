"""Retain retired associate IDs and replacement audit details.

This migration only extends the credential audit table. Associate records and
historical gate and canteen transactions remain unchanged.
"""

from alembic import op
import sqlalchemy as sa


revision = "0006_associate_credential_replacement"
down_revision = "0005_canteen_person_id_and_associate_default"
branch_labels = None
depends_on = None


TABLE = "associate_qr_credential_events"


def _columns(bind):
    return {column["name"] for column in sa.inspect(bind).get_columns(TABLE)}


def upgrade():
    bind = op.get_bind()
    if TABLE not in sa.inspect(bind).get_table_names():
        return

    columns = _columns(bind)
    additions = (
        ("previous_associate_id", sa.Column("previous_associate_id", sa.String(40), nullable=True)),
        ("new_associate_id", sa.Column("new_associate_id", sa.String(40), nullable=True)),
        ("previous_qr_token_hash", sa.Column("previous_qr_token_hash", sa.String(64), nullable=True)),
        ("replacement_reason", sa.Column("replacement_reason", sa.String(120), nullable=True)),
        (
            "replacement_status",
            sa.Column("replacement_status", sa.String(10), nullable=False, server_default="SUCCESS"),
        ),
    )
    for name, column in additions:
        if name not in columns:
            op.add_column(TABLE, column)

    indexes = {item["name"] for item in sa.inspect(bind).get_indexes(TABLE)}
    if "uq_associate_qr_events_previous_id" not in indexes:
        op.create_index(
            "uq_associate_qr_events_previous_id",
            TABLE,
            ["previous_associate_id"],
            unique=True,
        )


def downgrade():
    bind = op.get_bind()
    if TABLE not in sa.inspect(bind).get_table_names():
        return

    indexes = {item["name"] for item in sa.inspect(bind).get_indexes(TABLE)}
    if "uq_associate_qr_events_previous_id" in indexes:
        op.drop_index("uq_associate_qr_events_previous_id", table_name=TABLE)

    columns = _columns(bind)
    for name in (
        "replacement_status",
        "replacement_reason",
        "previous_qr_token_hash",
        "new_associate_id",
        "previous_associate_id",
    ):
        if name in columns:
            op.drop_column(TABLE, name)
