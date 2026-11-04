from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from backend.config import settings

connect_args = {"check_same_thread": False, "timeout": 30} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=connect_args, pool_pre_ping=True)
if settings.database_url.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def sqlite_pragmas(conn, _):
        cur = conn.cursor(); cur.execute("PRAGMA foreign_keys=ON"); cur.execute("PRAGMA journal_mode=WAL"); cur.execute("PRAGMA busy_timeout=30000"); cur.close()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
class Base(DeclarativeBase): pass

def init_db():
    from backend import models
    if settings.database_url.startswith("sqlite:///"):
        from pathlib import Path
        Path(settings.database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=engine)
    if settings.database_url.startswith("sqlite"):
        with engine.connect() as conn:
            # --- admins: add role column if missing ---
            cols = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(admins)").fetchall()]
            if cols and "role" not in cols:
                conn.exec_driver_sql("ALTER TABLE admins ADD COLUMN role VARCHAR(20) NOT NULL DEFAULT 'ADMIN'")
                conn.commit()

            # --- canteen_transactions: ensure person_type exists ---
            canteen_cols = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(canteen_transactions)").fetchall()]
            if canteen_cols:
                if "person_type" not in canteen_cols:
                    conn.exec_driver_sql("ALTER TABLE canteen_transactions ADD COLUMN person_type VARCHAR(10) NOT NULL DEFAULT 'ASSOCIATE'")
                if "meal_type" not in canteen_cols:
                    conn.exec_driver_sql("ALTER TABLE canteen_transactions ADD COLUMN meal_type VARCHAR(12)")
                if "person_name" not in canteen_cols:
                    conn.exec_driver_sql("ALTER TABLE canteen_transactions ADD COLUMN person_name VARCHAR(120)")
                # Migrate VISITOR person_type based on visitor IDs
                conn.exec_driver_sql(
                    "UPDATE canteen_transactions SET person_type = 'VISITOR' "
                    "WHERE person_type NOT IN ('VISITOR') "
                    "AND worker_id IN (SELECT visitor_id FROM visitors)"
                )
                # Migrate WORKER -> ASSOCIATE in person_type
                conn.exec_driver_sql(
                    "UPDATE canteen_transactions SET person_type = 'ASSOCIATE' "
                    "WHERE person_type = 'WORKER'"
                )
                conn.commit()

            # --- gate_transactions: add remark column if missing ---
            gate_cols = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(gate_transactions)").fetchall()]
            if gate_cols:
                if "remark" not in gate_cols:
                    conn.exec_driver_sql("ALTER TABLE gate_transactions ADD COLUMN remark VARCHAR(120)")
                # Migrate WORKER -> ASSOCIATE in person_type
                conn.exec_driver_sql(
                    "UPDATE gate_transactions SET person_type = 'ASSOCIATE' "
                    "WHERE person_type = 'WORKER'"
                )
                conn.commit()

            # --- workers table: add qr_code column if missing ---
            worker_cols = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(workers)").fetchall()]
            if worker_cols:
                if "qr_code" not in worker_cols:
                    conn.exec_driver_sql("ALTER TABLE workers ADD COLUMN qr_code VARCHAR(40)")
                # Add unique constraint on contact_no if not already present
                # SQLite does not support ADD CONSTRAINT, but the unique index
                # is created by create_all above if the table is new.
                conn.commit()

            # --- sequences: rename worker_no -> associate_no ---
            conn.exec_driver_sql(
                "UPDATE sequences SET name = 'associate_no' WHERE name = 'worker_no'"
            )
            conn.commit()

            # --- Ensure upload directories exist ---
            settings.upload_dir.mkdir(parents=True, exist_ok=True)
            settings.visitor_upload_dir.mkdir(parents=True, exist_ok=True)

def get_db():
    db = SessionLocal()
    try: yield db
    finally: db.close()
