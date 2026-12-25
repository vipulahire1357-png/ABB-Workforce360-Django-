"""Exercise scan serialization and audit privacy against an isolated SQLite file."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from backend.models import Associate, Base, CanteenTransaction, GateTransaction
from backend.services import canteen, gate
from backend.services.identity import unknown_qr_reference


@pytest.fixture
def scan_database(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'scans.sqlite3').as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(
            Associate(
                associate_no="WF-A-TEST",
                associate_id="WFQ-TEST-SCAN",
                name="Synthetic Associate",
                contractor_name="Test",
                joining_date=datetime(2026, 1, 1).date(),
                contact_no="9000000001",
                emergency_contact="9000000002",
                aadhaar_last4="1234",
                photo_path="test.jpg",
                status="Active",
            )
        )
        db.commit()
    yield engine
    engine.dispose()


def test_concurrent_scans_are_serialized(scan_database):
    now = datetime(2026, 1, 2, 12, tzinfo=ZoneInfo("Asia/Kolkata"))

    def race(service):
        barrier = Barrier(2)

        def run(_):
            with Session(scan_database) as db:
                barrier.wait(timeout=10)
                db.execute(text("BEGIN IMMEDIATE"))
                result = service.process_scan(db, "WFQ-TEST-SCAN", None)
                db.commit()
                return result

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, range(2)))

    with patch.object(gate, "now_local", return_value=now), patch.object(canteen, "now_local", return_value=now):
        gate_results = race(gate)
        assert sorted(result.accepted for result in gate_results) == [False, True]
        assert {result.reason for result in gate_results} == {"ENTRY_ACCEPTED", "NOT_YET_ELIGIBLE"}
        meal_results = race(canteen)
        assert sorted(result.accepted for result in meal_results) == [False, True]
        assert {result.reason for result in meal_results} == {"CANTEEN_SCAN_ACCEPTED", "MEAL_ALREADY_CONSUMED"}
    with Session(scan_database) as db:
        assert db.query(GateTransaction).count() == 2
        assert db.query(CanteenTransaction).count() == 2


def test_unknown_credentials_are_bounded_and_redacted(scan_database):
    from webapp.views import serialize_canteen, serialize_gate

    now = datetime(2026, 1, 2, 12, tzinfo=ZoneInfo("Asia/Kolkata"))
    secret = "arbitrary-sensitive-bearer-value"
    with patch.object(gate, "now_local", return_value=now), patch.object(canteen, "now_local", return_value=now):
        with Session(scan_database) as db:
            assert not gate.process_scan(db, secret, None).accepted
            assert not canteen.process_scan(db, secret, None).accepted
            db.commit()
            g = db.query(GateTransaction).one()
            c = db.query(CanteenTransaction).one()
            assert g.person_id == g.qr_code_scanned == c.person_id == unknown_qr_reference(secret)
            assert len(c.person_id) <= 40
            # Historical rows are redacted on output without modifying stored history.
            g.person_id = g.qr_code_scanned = c.person_id = secret
            assert secret not in str(serialize_gate(g))
            assert secret not in str(serialize_canteen(c))
            g.person_type = "ASSOCIATE"
            g.person_id = "WFQ-TEST-SCAN"
            assert secret not in str(serialize_gate(g))
            db.rollback()


def test_migrations_resolve_from_another_working_directory(tmp_path, monkeypatch):
    from backend.migrations.cli import check_database, upgrade_database

    engine = create_engine(f"sqlite:///{(tmp_path / 'migration.sqlite3').as_posix()}")
    monkeypatch.chdir(tmp_path)
    try:
        upgrade_database(engine)
        check_database(engine)
    finally:
        engine.dispose()
