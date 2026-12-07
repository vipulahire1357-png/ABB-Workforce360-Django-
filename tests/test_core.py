from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import zipfile
import pytest
from pypdf import PdfReader
from backend.schemas import AssociateCreate, WorkerCreate, StatusUpdate
from backend.services import cards
from backend.backup import create_backup, restore_backup


def test_registration_validation_normalizes_fields():
    w = AssociateCreate(
        name="  Ada   Associate ",
        contractor_name=" North   Works ",
        joining_date=date(2026, 1, 2),
        contact_no="+91 98765-43210",
        emergency_contact="9876543211",
        aadhaar_no="1234 5678 9012",
    )
    assert w.name == "Ada Associate"
    assert w.contact_no == "919876543210"
    assert w.aadhaar_no == "123456789012"


def test_worker_create_alias_works():
    w = WorkerCreate(
        name="Alias Test",
        contractor_name="Test Co",
        joining_date=date(2026, 1, 2),
        contact_no="9876543210",
        emergency_contact="9876543211",
        aadhaar_no="123456789012",
    )
    assert w.name == "Alias Test"


def test_reject_invalid_aadhaar_and_phone():
    import pytest

    with pytest.raises(ValueError):
        AssociateCreate(
            name="A",
            contractor_name="C",
            joining_date=date.today(),
            contact_no="123",
            emergency_contact="9876543210",
            aadhaar_no="123",
        )


def test_associate_id_hmac_is_stable_and_does_not_include_aadhaar(monkeypatch):
    from backend.services import identity

    monkeypatch.setattr(identity.settings, "worker_id_secret", "k" * 40)
    first = identity.new_associate_id("WF-A-1", "123456789012")
    assert first == identity.new_associate_id("WF-A-1", "123456789012")
    assert first != identity.new_associate_id("WF-A-2", "123456789012")
    assert "123456789012" not in first and first.startswith("WFQ-")


def test_worker_id_alias_works(monkeypatch):
    from backend.services import identity

    monkeypatch.setattr(identity.settings, "worker_id_secret", "k" * 40)
    result = identity.new_worker_id("WF-A-1", "123456789012")
    assert result.startswith("WFQ-")


def test_visitor_id_generation(monkeypatch):
    from backend.services import identity

    monkeypatch.setattr(identity.settings, "worker_id_secret", "k" * 40)
    first = identity.new_visitor_id("WF-V-1", "123456789012")
    assert first.startswith("VIS-")
    assert first == identity.new_visitor_id("WF-V-1", "123456789012")
    assert "123456789012" not in first


def test_status_is_limited_to_supported_values():
    import pytest

    assert StatusUpdate(status="Inactive").status == "Inactive"
    with pytest.raises(ValueError):
        StatusUpdate(status="Deleted")


def test_photo_validation_accepts_exact_200_kb_and_rejects_over_limit():
    import io, pytest
    from PIL import Image
    from backend.services.photos import validate_photo, MAX_BYTES

    buf = io.BytesIO()
    Image.new("RGB", (140, 180), (120, 80, 60)).save(buf, format="JPEG")
    exact = buf.getvalue() + b"\0" * (MAX_BYTES - len(buf.getvalue()))
    accepted = validate_photo(exact)
    assert len(accepted) == MAX_BYTES
    with pytest.raises(ValueError, match="200 KB"):
        validate_photo(exact + b"\0")


def test_determine_meal_type():
    from backend.services.canteen import determine_meal_type

    # Test within each meal window
    assert determine_meal_type(datetime(2026, 1, 1, 7, 30)) == "Breakfast"
    assert determine_meal_type(datetime(2026, 1, 1, 7, 0)) == "Breakfast"  # start boundary
    assert determine_meal_type(datetime(2026, 1, 1, 9, 0)) == "Breakfast"  # end boundary
    assert determine_meal_type(datetime(2026, 1, 1, 12, 30)) == "Lunch"
    assert determine_meal_type(datetime(2026, 1, 1, 15, 30)) == "Supper"
    assert determine_meal_type(datetime(2026, 1, 1, 19, 30)) == "Dinner"
    # Test outside all windows
    assert determine_meal_type(datetime(2026, 1, 1, 6, 59)) is None
    assert determine_meal_type(datetime(2026, 1, 1, 9, 1)) is None
    assert determine_meal_type(datetime(2026, 1, 1, 10, 30)) is None
    assert determine_meal_type(datetime(2026, 1, 1, 14, 30)) is None
    assert determine_meal_type(datetime(2026, 1, 1, 22, 0)) is None


def test_id_card_is_two_vertical_cr80_pages_and_has_expected_text(monkeypatch):
    import tempfile, gc

    tmp = tempfile.mkdtemp()
    tmp_path = Path(tmp)
    try:
        from PIL import Image

        logo = tmp_path / "logo.png"
        Image.new("RGB", (200, 70), (230, 0, 0)).save(logo)
        photo = tmp_path / "WFQ-test.jpg"
        Image.new("RGB", (300, 400), (100, 120, 140)).save(photo, format="JPEG")
        monkeypatch.setattr(cards.settings, "logo_path", logo)
        monkeypatch.setattr(cards.settings, "upload_dir", tmp_path)
        w = SimpleNamespace(
            associate_id="WFQ-0123456789ABCDEF0123",
            associate_no="WF-A-1",
            name="Test Associate",
            contractor_name="Test Contractor",
            joining_date=date(2026, 1, 2),
            contact_no="9876543210",
            emergency_contact="9876543211",
            photo_path=photo.name,
        )
        qr_secret = "WFQR2-" + "A" * 64
        reader = PdfReader(__import__("io").BytesIO(cards.card_pdf(w, qr_value=qr_secret)))
        assert len(reader.pages) == 2
        for page in reader.pages:
            assert abs(float(page.mediabox.width) - 54 * 72 / 25.4) < 0.1
            assert abs(float(page.mediabox.height) - 86 * 72 / 25.4) < 0.1
        front = reader.pages[0].extract_text()
        back = reader.pages[1].extract_text()
        assert "TEST ASSOCIATE" in front and "Test Contractor" in front
        assert w.associate_id in front
        assert qr_secret not in front + back
        assert w.associate_no in back
        # Joining date should NOT be on the printed card
        assert "02/01/2026" not in back
        assert "Aadhaar" not in front + back
    finally:
        gc.collect()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def test_card_handles_long_names_without_dropping_text(monkeypatch):
    import tempfile, gc

    tmp = tempfile.mkdtemp()
    tmp_path = Path(tmp)
    try:
        from PIL import Image

        logo = tmp_path / "logo.png"
        Image.new("RGB", (200, 70), (230, 0, 0)).save(logo)
        photo = tmp_path / "associate.jpg"
        Image.new("RGB", (300, 400), (100, 120, 140)).save(photo, format="JPEG")
        monkeypatch.setattr(cards.settings, "logo_path", logo)
        monkeypatch.setattr(cards.settings, "upload_dir", tmp_path)
        name = "A Long Associate Name With Several Words To Verify Wrapping Across The Card Width"
        contractor = "A Contractor Organization With A Long Registered Company Name"
        w = SimpleNamespace(
            associate_id="WFQ-0123456789ABCDEF0123",
            associate_no="WF-A-101",
            name=name,
            contractor_name=contractor,
            joining_date=date(2026, 1, 2),
            contact_no="1234567890123456",
            emergency_contact="9876543210987654",
            photo_path=photo.name,
        )
        reader = PdfReader(__import__("io").BytesIO(cards.card_pdf(w)))
        front = reader.pages[0].extract_text()
        back = reader.pages[1].extract_text()
        assert all(word.upper() in front for word in name.split())
        assert all(word in front for word in contractor.split())
        assert "1234567890123456" in back and "9876543210987654" in back
    finally:
        gc.collect()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def test_missing_photo_is_a_controlled_card_asset_error(monkeypatch):
    import pytest, tempfile, gc
    from backend.services.cards import CardAssetError
    from PIL import Image

    tmp = tempfile.mkdtemp()
    tmp_path = Path(tmp)
    try:
        logo = tmp_path / "logo.png"
        Image.new("RGB", (200, 70), (230, 0, 0)).save(logo)
        monkeypatch.setattr(cards.settings, "logo_path", logo)
        monkeypatch.setattr(cards.settings, "upload_dir", tmp_path)
        w = SimpleNamespace(
            associate_id="WFQ-TEST",
            associate_no="WF-A-1",
            name="Test",
            contractor_name="Test",
            joining_date=date(2026, 1, 2),
            contact_no="9876543210",
            emergency_contact="9876543211",
            photo_path="missing.jpg",
        )
        with pytest.raises(CardAssetError):
            cards.card_pdf(w)
        (tmp_path / "missing.jpg").write_bytes(b"not an image")
        with pytest.raises(CardAssetError):
            cards.card_pdf(w)
    finally:
        gc.collect()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def test_missing_official_logo_is_a_controlled_card_asset_error(monkeypatch):
    import pytest, tempfile, gc

    tmp = tempfile.mkdtemp()
    tmp_path = Path(tmp)
    try:
        from backend.services.cards import CardAssetError

        monkeypatch.setattr(cards.settings, "logo_path", tmp_path / "missing.svg")
        w = SimpleNamespace(
            associate_id="WFQ-TEST",
            associate_no="WF-A-1",
            name="Test",
            contractor_name="Test",
            joining_date=date(2026, 1, 2),
            contact_no="9876543210",
            emergency_contact="9876543211",
            photo_path="missing.jpg",
        )
        with pytest.raises(CardAssetError):
            cards.card_pdf(w)
    finally:
        gc.collect()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def test_canteen_schema_migration_preserves_associate_transactions():
    from sqlalchemy import create_engine
    from backend import db as dbmod

    old_engine = dbmod.engine
    legacy_engine = create_engine("sqlite://")
    dbmod.engine = legacy_engine
    try:
        with legacy_engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE canteen_transactions ("
                "id INTEGER PRIMARY KEY, worker_id VARCHAR(40) NOT NULL, "
                "business_date DATE NOT NULL, scan_timestamp DATETIME NOT NULL, "
                "gate_entry_id INTEGER, operator_id INTEGER, "
                "scan_result VARCHAR(10) NOT NULL, rejection_reason VARCHAR(60))"
            )
            conn.exec_driver_sql("CREATE TABLE visitors (visitor_id VARCHAR(40) PRIMARY KEY)")
            conn.exec_driver_sql("INSERT INTO visitors (visitor_id) VALUES ('VIS-LEGACY')")
            conn.exec_driver_sql(
                "INSERT INTO canteen_transactions "
                "(id, worker_id, business_date, scan_timestamp, scan_result) "
                "VALUES (1, 'WFQ-LEGACY', '2026-01-01', '2026-01-01 08:00:00', 'ACCEPTED')"
            )
            conn.exec_driver_sql(
                "INSERT INTO canteen_transactions "
                "(id, worker_id, business_date, scan_timestamp, scan_result) "
                "VALUES (2, 'VIS-LEGACY', '2026-01-01', '2026-01-01 08:01:00', 'REJECTED')"
            )

        dbmod.init_db()

        with legacy_engine.connect() as conn:
            columns = {row[1]: row for row in conn.exec_driver_sql("PRAGMA table_info(canteen_transactions)")}
            assert "person_id" in columns
            assert "worker_id" not in columns
            assert columns["person_type"][4] == "'ASSOCIATE'"
            assert "person_type" in columns
            assert "meal_type" in columns
            assert "person_name" in columns
            row = conn.exec_driver_sql("SELECT person_id, person_type FROM canteen_transactions WHERE id = 1").one()
            visitor_row = conn.exec_driver_sql(
                "SELECT person_id, person_type FROM canteen_transactions WHERE id = 2"
            ).one()
        # WORKER records should be migrated to ASSOCIATE
        assert row == ("WFQ-LEGACY", "ASSOCIATE")
        assert visitor_row == ("VIS-LEGACY", "VISITOR")
    finally:
        legacy_engine.dispose()
        dbmod.engine = old_engine


def test_canteen_person_id_migration_upgrade_and_downgrade_preserve_rows():
    from alembic import command
    from sqlalchemy import create_engine, inspect, text
    from backend.migrations.cli import alembic_config
    from backend.models import CanteenTransaction

    assert "person_id" in CanteenTransaction.__table__.c
    assert "worker_id" not in CanteenTransaction.__table__.c
    assert CanteenTransaction.__table__.c.person_type.default.arg == "ASSOCIATE"
    assert CanteenTransaction.__table__.c.person_type.server_default.arg == "ASSOCIATE"

    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            command.upgrade(alembic_config(conn), "0004_secure_associate_qr_credentials")
            conn.execute(
                text(
                    "INSERT INTO canteen_transactions "
                    "(id, worker_id, person_type, business_date, scan_timestamp, scan_result) VALUES "
                    "(1, 'ASSOCIATE-1', 'ASSOCIATE', '2026-01-01', '2026-01-01 08:00:00', 'ACCEPTED'), "
                    "(2, 'VISITOR-1', 'VISITOR', '2026-01-01', '2026-01-01 08:01:00', 'ACCEPTED'), "
                    "(3, 'LEGACY-WORKER-1', 'WORKER', '2026-01-01', '2026-01-01 08:02:00', 'REJECTED')"
                )
            )

        with engine.begin() as conn:
            command.upgrade(alembic_config(conn), "head")
        with engine.begin() as conn:
            columns = {column["name"]: column for column in inspect(conn).get_columns("canteen_transactions")}
            indexes = {index["name"] for index in inspect(conn).get_indexes("canteen_transactions")}
            assert "person_id" in columns and "worker_id" not in columns
            assert columns["person_type"]["default"] == "'ASSOCIATE'"
            assert "ix_canteen_person_date" in indexes
            assert "ix_canteen_transactions_person_id" in indexes
            assert "ix_canteen_worker_date" not in indexes
            rows = conn.execute(text("SELECT id, person_id, person_type FROM canteen_transactions ORDER BY id")).all()
            assert rows == [
                (1, "ASSOCIATE-1", "ASSOCIATE"),
                (2, "VISITOR-1", "VISITOR"),
                (3, "LEGACY-WORKER-1", "WORKER"),
            ]
            conn.execute(
                text(
                    "INSERT INTO canteen_transactions "
                    "(person_id, business_date, scan_timestamp, scan_result) "
                    "VALUES ('NEW-DEFAULT', '2026-01-01', '2026-01-01 08:03:00', 'ACCEPTED')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO canteen_transactions "
                    "(person_id, person_type, business_date, scan_timestamp, scan_result) VALUES "
                    "('NEW-VISITOR', 'VISITOR', '2026-01-01', '2026-01-01 08:04:00', 'ACCEPTED'), "
                    "('NEW-ASSOCIATE', 'ASSOCIATE', '2026-01-01', '2026-01-01 08:05:00', 'ACCEPTED')"
                )
            )
            assert (
                conn.execute(
                    text("SELECT person_type FROM canteen_transactions WHERE person_id='NEW-DEFAULT'")
                ).scalar_one()
                == "ASSOCIATE"
            )
            assert (
                conn.execute(
                    text("SELECT person_type FROM canteen_transactions WHERE person_id='NEW-VISITOR'")
                ).scalar_one()
                == "VISITOR"
            )
            assert (
                conn.execute(
                    text("SELECT person_type FROM canteen_transactions WHERE person_id='NEW-ASSOCIATE'")
                ).scalar_one()
                == "ASSOCIATE"
            )
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []

        with engine.begin() as conn:
            command.downgrade(alembic_config(conn), "0004_secure_associate_qr_credentials")
        with engine.connect() as conn:
            columns = {column["name"]: column for column in inspect(conn).get_columns("canteen_transactions")}
            indexes = {index["name"] for index in inspect(conn).get_indexes("canteen_transactions")}
            assert "worker_id" in columns and "person_id" not in columns
            assert columns["person_type"]["default"] == "'WORKER'"
            assert "ix_canteen_worker_date" in indexes
            assert "ix_canteen_transactions_worker_id" in indexes
            rows = conn.execute(text("SELECT id, worker_id, person_type FROM canteen_transactions ORDER BY id")).all()
            assert rows == [
                (1, "ASSOCIATE-1", "ASSOCIATE"),
                (2, "VISITOR-1", "VISITOR"),
                (3, "LEGACY-WORKER-1", "WORKER"),
                (4, "NEW-DEFAULT", "ASSOCIATE"),
                (5, "NEW-VISITOR", "VISITOR"),
                (6, "NEW-ASSOCIATE", "ASSOCIATE"),
            ]
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []

        with engine.begin() as conn:
            command.upgrade(alembic_config(conn), "head")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM canteen_transactions")).scalar_one() == 6
            assert (
                conn.execute(text("SELECT person_id FROM canteen_transactions WHERE id=1")).scalar_one()
                == "ASSOCIATE-1"
            )
    finally:
        engine.dispose()


def test_listing_index_migration_upgrades_and_downgrades_without_data_loss():
    from alembic import command
    from sqlalchemy import create_engine, inspect
    from backend.migrations.cli import alembic_config, upgrade_database

    engine = create_engine("sqlite://")
    try:
        upgrade_database(engine)
        with engine.connect() as conn:
            assert "ix_gate_event_scan_id" in {
                index["name"] for index in inspect(conn).get_indexes("gate_transactions")
            }
            assert "ix_gate_presence_person_scan" in {
                index["name"] for index in inspect(conn).get_indexes("gate_transactions")
            }
            worker_columns = {column["name"] for column in inspect(conn).get_columns("workers")}
            assert {
                "qr_token_hash",
                "qr_token_encrypted",
                "qr_credential_version",
                "qr_credential_status",
            } <= worker_columns
            assert "uq_workers_qr_token_hash" in {index["name"] for index in inspect(conn).get_indexes("workers")}
            assert "associate_qr_credential_events" in inspect(conn).get_table_names()
            audit_columns = {column["name"] for column in inspect(conn).get_columns("associate_qr_credential_events")}
            assert {
                "previous_associate_id",
                "new_associate_id",
                "previous_qr_token_hash",
                "replacement_reason",
                "replacement_status",
            } <= audit_columns
            assert "uq_associate_qr_events_previous_id" in {
                index["name"] for index in inspect(conn).get_indexes("associate_qr_credential_events")
            }
            assert "ix_workers_aadhaar_last4" in {index["name"] for index in inspect(conn).get_indexes("workers")}
            assert "ix_visitors_status_aadhaar_last4" in {
                index["name"] for index in inspect(conn).get_indexes("visitors")
            }
            assert conn.exec_driver_sql("SELECT COUNT(*) FROM gate_transactions").scalar_one() == 0

        with engine.begin() as conn:
            command.downgrade(alembic_config(conn), "0001_legacy_sqlite_baseline")
        with engine.connect() as conn:
            assert "ix_gate_event_scan_id" not in {
                index["name"] for index in inspect(conn).get_indexes("gate_transactions")
            }
            assert "ix_gate_presence_person_scan" not in {
                index["name"] for index in inspect(conn).get_indexes("gate_transactions")
            }
            worker_columns = {column["name"] for column in inspect(conn).get_columns("workers")}
            assert "qr_token_hash" not in worker_columns
            assert "associate_qr_credential_events" not in inspect(conn).get_table_names()

        with engine.begin() as conn:
            command.upgrade(alembic_config(conn), "head")
        with engine.connect() as conn:
            assert "ix_gate_event_scan_id" in {
                index["name"] for index in inspect(conn).get_indexes("gate_transactions")
            }
            assert "ix_gate_presence_person_scan" in {
                index["name"] for index in inspect(conn).get_indexes("gate_transactions")
            }
    finally:
        engine.dispose()


def test_gate_migration_adds_remark_and_migrates_person_type():
    from sqlalchemy import create_engine
    from backend import db as dbmod

    old_engine = dbmod.engine
    legacy_engine = create_engine("sqlite://")
    dbmod.engine = legacy_engine
    try:
        with legacy_engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE gate_transactions ("
                "id INTEGER PRIMARY KEY, event_date DATE NOT NULL, "
                "scan_timestamp DATETIME NOT NULL, person_id VARCHAR(40) NOT NULL, "
                "person_type VARCHAR(10) NOT NULL, event_type VARCHAR(5) NOT NULL, "
                "barcode_scanned VARCHAR(120) NOT NULL, validation_result VARCHAR(10) NOT NULL, "
                "rejection_reason VARCHAR(60), operator_id INTEGER)"
            )
            conn.exec_driver_sql(
                "INSERT INTO gate_transactions (id, event_date, scan_timestamp, person_id, "
                "person_type, event_type, barcode_scanned, validation_result) "
                "VALUES (1, '2026-01-01', '2026-01-01 08:00:00', 'WFQ-TEST', "
                "'WORKER', 'ENTRY', 'WFQ-TEST', 'ACCEPTED')"
            )

        dbmod.init_db()

        with legacy_engine.connect() as conn:
            columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(gate_transactions)")}
            assert "remark" in columns
            row = conn.exec_driver_sql("SELECT person_type FROM gate_transactions WHERE id = 1").one()
        assert row[0] == "ASSOCIATE"
    finally:
        legacy_engine.dispose()
        dbmod.engine = old_engine


def test_sequence_migration_renames_worker_no():
    from sqlalchemy import create_engine
    from backend import db as dbmod

    old_engine = dbmod.engine
    legacy_engine = create_engine("sqlite://")
    dbmod.engine = legacy_engine
    try:
        with legacy_engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE sequences (name VARCHAR(40) PRIMARY KEY, current_val INTEGER NOT NULL DEFAULT 0)"
            )
            conn.exec_driver_sql("INSERT INTO sequences (name, current_val) VALUES ('worker_no', 5)")

        dbmod.init_db()

        with legacy_engine.connect() as conn:
            rows = conn.exec_driver_sql("SELECT name, value FROM sequences").fetchall()
        names = {r[0] for r in rows}
        assert "associate_no" in names
        assert "worker_no" not in names
        assert dict(rows)["associate_no"] == 5
    finally:
        legacy_engine.dispose()
        dbmod.engine = old_engine


def test_backup_archive_integrity_includes_database_and_photos(tmp_path):
    database_dir = tmp_path / "live-data"
    database_dir.mkdir()
    database_file = database_dir / "wir.sqlite3"
    with sqlite3.connect(database_file) as db:
        db.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO sample (value) VALUES ('preserved')")
    associates = tmp_path / "associates"
    visitors = tmp_path / "visitors"
    associates.mkdir()
    visitors.mkdir()
    (associates / "associate.jpg").write_bytes(b"associate-photo")
    (visitors / "visitor.jpg").write_bytes(b"visitor-photo")

    archive_path = create_backup(database_file, associates, visitors, tmp_path / "off-host-backups")
    restored_dir = restore_backup(archive_path, tmp_path / "restored")
    with zipfile.ZipFile(archive_path) as archive:
        assert archive.testzip() is None
        assert "database/wir.sqlite3" in archive.namelist()
        assert "uploads/associates/associate.jpg" in archive.namelist()
        assert "uploads/visitors/visitor.jpg" in archive.namelist()
    with sqlite3.connect(restored_dir / "database" / "wir.sqlite3") as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("SELECT value FROM sample").fetchone()[0] == "preserved"
    assert (restored_dir / "uploads" / "associates" / "associate.jpg").read_bytes() == b"associate-photo"
    assert (restored_dir / "uploads" / "visitors" / "visitor.jpg").read_bytes() == b"visitor-photo"
    with pytest.raises(FileExistsError):
        restore_backup(archive_path, restored_dir)
