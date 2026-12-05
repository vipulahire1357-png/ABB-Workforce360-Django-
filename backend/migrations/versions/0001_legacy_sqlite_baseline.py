"""Adopt legacy Workforce 360 SQLite schemas and apply additive compatibility changes."""

from alembic import op
import sqlalchemy as sa

revision = "0001_legacy_sqlite_baseline"
down_revision = None
branch_labels = None
depends_on = None

# Frozen schema for the initial release. Keep this revision self-contained: later
# SQLAlchemy model changes belong in new Alembic revisions, not this baseline.
TABLE_DDL = (
    """CREATE TABLE IF NOT EXISTS admins (
        id INTEGER NOT NULL PRIMARY KEY,
        username VARCHAR(80) NOT NULL UNIQUE,
        password_hash VARCHAR(255) NOT NULL,
        role VARCHAR(20) NOT NULL CHECK (role IN ('ADMIN', 'GATE', 'CANTEEN'))
    )""",
    """CREATE TABLE IF NOT EXISTS auth_login_attempts (
        bucket_hash VARCHAR(64) NOT NULL PRIMARY KEY,
        failure_count INTEGER NOT NULL,
        window_started_at DATETIME NOT NULL,
        blocked_until DATETIME
    )""",
    """CREATE TABLE IF NOT EXISTS sequences (
        name VARCHAR(40) NOT NULL PRIMARY KEY,
        value INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS workers (
        id INTEGER NOT NULL PRIMARY KEY,
        worker_no VARCHAR(40) NOT NULL UNIQUE,
        worker_id VARCHAR(40) NOT NULL UNIQUE,
        name VARCHAR(120) NOT NULL,
        contractor_name VARCHAR(120) NOT NULL,
        joining_date DATE NOT NULL,
        contact_no VARCHAR(16) NOT NULL,
        emergency_contact VARCHAR(16) NOT NULL,
        aadhaar_encrypted VARCHAR(512),
        aadhaar_last4 VARCHAR(4) NOT NULL,
        photo_path VARCHAR(255) NOT NULL,
        status VARCHAR(8) NOT NULL CHECK (status IN ('Active','Inactive')),
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL,
        qr_code VARCHAR(40),
        CONSTRAINT uq_associate_contact UNIQUE (contact_no)
    )""",
    """CREATE TABLE IF NOT EXISTS gate_transactions (
        id INTEGER NOT NULL PRIMARY KEY,
        event_date DATE NOT NULL,
        scan_timestamp DATETIME NOT NULL,
        person_id VARCHAR(40) NOT NULL,
        person_type VARCHAR(10) NOT NULL,
        event_type VARCHAR(10),
        barcode_scanned VARCHAR(120) NOT NULL,
        validation_result VARCHAR(10) NOT NULL,
        rejection_reason VARCHAR(60),
        operator_id INTEGER REFERENCES admins (id),
        remark VARCHAR(120)
    )""",
    """CREATE TABLE IF NOT EXISTS visitors (
        id INTEGER NOT NULL PRIMARY KEY,
        visitor_no VARCHAR(40) NOT NULL UNIQUE,
        visitor_id VARCHAR(40) NOT NULL UNIQUE,
        name VARCHAR(120) NOT NULL,
        company_name VARCHAR(120) NOT NULL,
        location VARCHAR(120) NOT NULL,
        host VARCHAR(120) NOT NULL,
        purpose VARCHAR(255) NOT NULL,
        contact_no VARCHAR(16) NOT NULL,
        aadhaar_encrypted VARCHAR(512),
        aadhaar_last4 VARCHAR(4) NOT NULL,
        photo_path VARCHAR(255),
        registration_timestamp DATETIME NOT NULL,
        expiration_timestamp DATETIME NOT NULL,
        status VARCHAR(10) NOT NULL CHECK (status IN ('Active','Inactive')),
        created_by INTEGER REFERENCES admins (id),
        created_at DATETIME NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS canteen_transactions (
        id INTEGER NOT NULL PRIMARY KEY,
        worker_id VARCHAR(40) NOT NULL,
        person_type VARCHAR(10) NOT NULL,
        business_date DATE NOT NULL,
        scan_timestamp DATETIME NOT NULL,
        gate_entry_id INTEGER REFERENCES gate_transactions (id),
        operator_id INTEGER REFERENCES admins (id),
        scan_result VARCHAR(10) NOT NULL,
        rejection_reason VARCHAR(60),
        meal_type VARCHAR(12),
        person_name VARCHAR(120)
    )""",
)

V1_INDEXES = (
    ("ix_auth_login_attempts_blocked_until", "auth_login_attempts", ("blocked_until",), False),
    ("ix_auth_login_attempts_window_started", "auth_login_attempts", ("window_started_at",), False),
    ("ix_workers_name", "workers", ("name",), False),
    ("ix_workers_worker_id", "workers", ("worker_id",), True),
    ("ix_workers_worker_no", "workers", ("worker_no",), True),
    ("ix_visitors_name", "visitors", ("name",), False),
    ("ix_visitors_status", "visitors", ("status",), False),
    ("ix_visitors_visitor_id", "visitors", ("visitor_id",), True),
    ("ix_visitors_visitor_no", "visitors", ("visitor_no",), True),
    ("ix_gate_person_date", "gate_transactions", ("person_id", "event_date"), False),
    ("ix_gate_event_date", "gate_transactions", ("event_date",), False),
    ("ix_gate_transactions_event_date", "gate_transactions", ("event_date",), False),
    ("ix_gate_transactions_person_id", "gate_transactions", ("person_id",), False),
    ("ix_gate_transactions_scan_timestamp", "gate_transactions", ("scan_timestamp",), False),
    ("ix_canteen_worker_date", "canteen_transactions", ("worker_id", "business_date"), False),
    ("ix_canteen_business_date", "canteen_transactions", ("business_date",), False),
    ("ix_canteen_transactions_business_date", "canteen_transactions", ("business_date",), False),
    ("ix_canteen_transactions_worker_id", "canteen_transactions", ("worker_id",), False),
)


def _tables(bind):
    return set(sa.inspect(bind).get_table_names())


def _columns(bind, table):
    return {column["name"] for column in sa.inspect(bind).get_columns(table)}


def _add_column(bind, table, name, column):
    if table in _tables(bind) and name not in _columns(bind, table):
        op.add_column(table, column)


def _create_v1_schema(bind):
    for statement in TABLE_DDL:
        op.execute(sa.text(statement))
    for name, table, columns, unique in V1_INDEXES:
        if table not in _tables(bind) or not set(columns).issubset(_columns(bind, table)):
            continue
        op.create_index(name, table, list(columns), unique=unique, if_not_exists=True)


def _migrate_sequence_name(bind):
    if "sequences" not in _tables(bind):
        return
    columns = _columns(bind, "sequences")
    value_column = "value" if "value" in columns else "current_val" if "current_val" in columns else None
    if value_column is None:
        return
    rows = bind.execute(
        sa.text(f"SELECT name, {value_column} FROM sequences WHERE name IN ('worker_no', 'associate_no')")
    ).all()
    values = dict(rows)
    if "worker_no" in values:
        if "associate_no" in values:
            bind.execute(
                sa.text(f"UPDATE sequences SET {value_column} = :value WHERE name = 'associate_no'"),
                {"value": max(values["worker_no"], values["associate_no"])},
            )
            bind.execute(sa.text("DELETE FROM sequences WHERE name = 'worker_no'"))
        else:
            bind.execute(sa.text("UPDATE sequences SET name = 'associate_no' WHERE name = 'worker_no'"))
    if value_column == "current_val":
        op.alter_column("sequences", "current_val", new_column_name="value")


def _ensure_associate_contact_unique(bind):
    if "workers" not in _tables(bind):
        return
    if "contact_no" not in _columns(bind, "workers"):
        return
    inspector = sa.inspect(bind)
    if any(
        set(item.get("column_names") or ()) == {"contact_no"} for item in inspector.get_unique_constraints("workers")
    ):
        return
    if any(
        index.get("unique") and set(index.get("column_names") or ()) == {"contact_no"}
        for index in inspector.get_indexes("workers")
    ):
        return
    duplicate = bind.execute(sa.text("SELECT 1 FROM workers GROUP BY contact_no HAVING COUNT(*) > 1 LIMIT 1")).first()
    if duplicate:
        raise RuntimeError(
            "Migration stopped: duplicate associate contacts exist; resolve them from a protected data audit before retrying"
        )
    op.create_index("uq_associate_contact_migration", "workers", ["contact_no"], unique=True)


def upgrade():
    bind = op.get_bind()
    # Existing tables are preserved; missing tables use this revision's frozen DDL.
    _create_v1_schema(bind)

    _add_column(bind, "admins", "role", sa.Column("role", sa.String(20), nullable=False, server_default="ADMIN"))

    _add_column(
        bind,
        "canteen_transactions",
        "person_type",
        sa.Column("person_type", sa.String(10), nullable=False, server_default="ASSOCIATE"),
    )
    _add_column(bind, "canteen_transactions", "meal_type", sa.Column("meal_type", sa.String(12), nullable=True))
    _add_column(bind, "canteen_transactions", "person_name", sa.Column("person_name", sa.String(120), nullable=True))
    if "canteen_transactions" in _tables(bind) and "worker_id" in _columns(bind, "canteen_transactions"):
        bind.execute(
            sa.text(
                "UPDATE canteen_transactions SET person_type = 'VISITOR' "
                "WHERE person_type != 'VISITOR' "
                "AND worker_id IN (SELECT visitor_id FROM visitors)"
            )
        )
        bind.execute(sa.text("UPDATE canteen_transactions SET person_type = 'ASSOCIATE' WHERE person_type = 'WORKER'"))

    _add_column(bind, "gate_transactions", "remark", sa.Column("remark", sa.String(120), nullable=True))
    if "gate_transactions" in _tables(bind) and "person_type" in _columns(bind, "gate_transactions"):
        bind.execute(sa.text("UPDATE gate_transactions SET person_type = 'ASSOCIATE' WHERE person_type = 'WORKER'"))

    _add_column(bind, "workers", "qr_code", sa.Column("qr_code", sa.String(40), nullable=True))
    _ensure_associate_contact_unique(bind)
    _migrate_sequence_name(bind)


def downgrade():
    raise RuntimeError(
        "The legacy schema baseline is intentionally irreversible. Restore the verified pre-upgrade backup to roll back."
    )
