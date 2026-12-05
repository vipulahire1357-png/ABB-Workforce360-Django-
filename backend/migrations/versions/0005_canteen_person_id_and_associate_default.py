"""Rename canteen worker_id to person_id and set the ASSOCIATE database default.

The migration preserves historical person_type values and every transaction row.
"""

from alembic import op
import sqlalchemy as sa

revision = "0005_canteen_person_id_and_associate_default"
down_revision = "0004_secure_associate_qr_credentials"
branch_labels = None
depends_on = None

TABLE = "canteen_transactions"
OLD_INDEXES = ("ix_canteen_worker_date", "ix_canteen_transactions_worker_id")
NEW_INDEXES = ("ix_canteen_person_date", "ix_canteen_transactions_person_id")


def _tables(bind):
    return set(sa.inspect(bind).get_table_names())


def _columns(bind):
    return {column["name"] for column in sa.inspect(bind).get_columns(TABLE)}


def _drop_indexes(bind, names):
    if TABLE not in _tables(bind):
        return
    existing = {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}
    for name in names:
        if name in existing:
            op.drop_index(name, table_name=TABLE)


def _create_indexes(bind, names, person_column):
    if TABLE not in _tables(bind) or person_column not in _columns(bind):
        return
    existing = {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}
    if names[0] not in existing:
        op.create_index(names[0], TABLE, [person_column, "business_date"])
    existing = {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}
    if names[1] not in existing:
        op.create_index(names[1], TABLE, [person_column])


def upgrade():
    bind = op.get_bind()
    if TABLE not in _tables(bind):
        return

    columns = _columns(bind)
    if "worker_id" in columns and "person_id" in columns:
        raise RuntimeError("Migration stopped: canteen_transactions contains both worker_id and person_id")
    if "worker_id" not in columns and "person_id" not in columns:
        raise RuntimeError("Migration stopped: canteen_transactions has no person identifier column")

    _drop_indexes(bind, OLD_INDEXES)
    with op.batch_alter_table(TABLE, recreate="always") as batch:
        if "worker_id" in columns:
            batch.alter_column(
                "worker_id",
                new_column_name="person_id",
                existing_type=sa.String(40),
                existing_nullable=False,
            )
        if "person_type" in columns:
            batch.alter_column(
                "person_type",
                existing_type=sa.String(10),
                existing_nullable=False,
                server_default=sa.text("'ASSOCIATE'"),
            )
        else:
            batch.add_column(
                sa.Column("person_type", sa.String(10), nullable=False, server_default=sa.text("'ASSOCIATE'"))
            )

    _create_indexes(bind, NEW_INDEXES, "person_id")


def downgrade():
    bind = op.get_bind()
    if TABLE not in _tables(bind):
        return

    columns = _columns(bind)
    if "person_id" in columns and "worker_id" in columns:
        raise RuntimeError("Downgrade stopped: canteen_transactions contains both person_id and worker_id")
    if "person_id" not in columns and "worker_id" not in columns:
        raise RuntimeError("Downgrade stopped: canteen_transactions has no person identifier column")

    _drop_indexes(bind, NEW_INDEXES)
    with op.batch_alter_table(TABLE, recreate="always") as batch:
        if "person_id" in columns:
            batch.alter_column(
                "person_id",
                new_column_name="worker_id",
                existing_type=sa.String(40),
                existing_nullable=False,
            )
        if "person_type" in columns:
            batch.alter_column(
                "person_type",
                existing_type=sa.String(10),
                existing_nullable=False,
                server_default=sa.text("'WORKER'"),
            )

    _create_indexes(bind, OLD_INDEXES, "worker_id")
