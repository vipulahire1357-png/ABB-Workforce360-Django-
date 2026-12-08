"""System Exit, business-day boundary, manual-exit policy and timezone validation."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.config import Settings, settings
from backend.db import Base
from backend.models import Associate, AssociateQrCredentialEvent, GateTransaction, Visitor
from backend.services import gate as gate_service
from backend.services import system_exit
from backend.services.timezone import SiteTimezoneError, business_date_for, site_tz


class SystemExitTestCase(unittest.TestCase):
    def setUp(self):
        self._folder = TemporaryDirectory()
        path = Path(self._folder.name, "system-exit.sqlite3").as_posix()
        self.engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)
        self.tz = site_tz()
        self.day = datetime.now(self.tz).date() - timedelta(days=5)

    def tearDown(self):
        self.engine.dispose()
        self._folder.cleanup()

    def at(self, day, hour, minute=0):
        return datetime.combine(day, time(hour, minute), tzinfo=self.tz)

    def add_associate(self, db, associate_id, number, *, status="Active", contact="9876500001"):
        associate = Associate(
            associate_no=number,
            associate_id=associate_id,
            name=f"Associate {number}",
            contractor_name="Test",
            joining_date=self.day,
            contact_no=contact,
            emergency_contact="9876500999",
            aadhaar_last4="0001",
            photo_path="missing.jpg",
            status=status,
        )
        db.add(associate)
        db.flush()
        return associate

    def add_visitor(self, db, visitor_id, *, status="Active", expires=None):
        visitor = Visitor(
            visitor_no=f"WF-V-{visitor_id}",
            visitor_id=visitor_id,
            name=f"Visitor {visitor_id}",
            company_name="Example",
            location="Site",
            host="Host",
            purpose="Visit",
            contact_no="9876501001",
            aadhaar_last4="1001",
            registration_timestamp=self.at(self.day, 9),
            expiration_timestamp=expires or self.at(self.day, 23, 59),
            status=status,
        )
        db.add(visitor)
        db.flush()
        return visitor

    def add_event(self, db, person_id, person_type, event_type, moment, result="ACCEPTED"):
        db.add(
            GateTransaction(
                event_date=business_date_for(moment),
                scan_timestamp=moment,
                person_id=person_id,
                person_type=person_type,
                event_type=event_type,
                qr_code_scanned=person_id,
                validation_result=result,
            )
        )
        db.flush()

    def system_exits(self, db):
        return db.scalars(
            select(GateTransaction)
            .where(GateTransaction.qr_code_scanned == system_exit.SYSTEM_EXIT_QR_REFERENCE)
            .order_by(GateTransaction.person_id)
        ).all()


class BusinessDayTests(SystemExitTestCase):
    def test_business_day_starts_at_system_exit_hour(self):
        self.assertEqual(business_date_for(self.at(self.day, 23, 59)), self.day)
        self.assertEqual(business_date_for(self.at(self.day + timedelta(days=1), 0, 30)), self.day)
        self.assertEqual(business_date_for(self.at(self.day + timedelta(days=1), 2, 59)), self.day)
        self.assertEqual(business_date_for(self.at(self.day + timedelta(days=1), 3, 0)), self.day + timedelta(days=1))

    def test_night_shift_scan_after_midnight_is_an_exit(self):
        with self.Session() as db:
            self.add_associate(db, "WFQ-NIGHT", "WF-A-NIGHT")
            self.add_event(db, "WFQ-NIGHT", "ASSOCIATE", "ENTRY", self.at(self.day, 21))
            db.commit()
            with patch.object(gate_service, "now_local", return_value=self.at(self.day + timedelta(days=1), 0, 30)):
                result = gate_service.process_scan(db, "WFQ-NIGHT", None)
            self.assertTrue(result.accepted)
            self.assertEqual(result.event_type, "EXIT")

    def test_manual_exit_after_midnight_closes_previous_evening_entry(self):
        with self.Session() as db:
            self.add_associate(db, "WFQ-LATE", "WF-A-LATE")
            self.add_event(db, "WFQ-LATE", "ASSOCIATE", "ENTRY", self.at(self.day, 21))
            db.commit()
            with patch.object(gate_service, "now_local", return_value=self.at(self.day + timedelta(days=1), 0, 30)):
                result = gate_service.process_manual_exit(db, "wf-a-late", None)
            self.assertTrue(result.accepted, result.reason)
            exit_row = db.get(GateTransaction, result.transaction_id)
            self.assertEqual(exit_row.event_date, self.day)
            self.assertEqual(exit_row.remark, gate_service.MANUAL_EXIT_REMARK)

    def test_manual_exit_window_uses_settings_and_closes_at_system_exit_hour(self):
        with patch.object(settings, "manual_exit_associate_hour", 18):
            self.assertEqual(gate_service.manual_exit_policy("ASSOCIATE", self.at(self.day, 17, 59)), (False, "18:00"))
            self.assertEqual(gate_service.manual_exit_policy("ASSOCIATE", self.at(self.day, 18)), (True, "18:00"))
        self.assertTrue(gate_service.manual_exit_policy("VISITOR", self.at(self.day, 2, 59))[0])
        self.assertFalse(gate_service.manual_exit_policy("VISITOR", self.at(self.day, 3))[0])

    def test_expired_visitor_cannot_be_manually_exited(self):
        with self.Session() as db:
            visitor = self.add_visitor(db, "VIS-EXPIRED-ACTIVE", status="Active", expires=self.at(self.day, 19))
            self.add_event(db, "VIS-EXPIRED-ACTIVE", "VISITOR", "ENTRY", self.at(self.day, 18))
            db.commit()
            with patch.object(gate_service, "now_local", return_value=self.at(self.day, 21)):
                result = gate_service.process_manual_exit(db, "VIS-EXPIRED-ACTIVE", None)
        self.assertFalse(result.accepted)
        self.assertEqual(result.reason, "VISITOR_EXPIRED")
        self.assertEqual(visitor.status, "Active")

    def test_internal_whitespace_is_not_joined(self):
        with self.Session() as db:
            self.add_associate(db, "WFQ-SPACE", "WF-A-1")
            db.commit()
            with patch.object(gate_service, "now_local", return_value=self.at(self.day, 22)):
                result = gate_service.process_manual_exit(db, "WF-A 1", None)
            self.assertEqual(result.reason, "INVALID_ID")


class SystemExitTests(SystemExitTestCase):
    def test_closes_open_entries_of_ended_days_including_inactive_and_expired(self):
        next_day = self.day + timedelta(days=1)
        with self.Session() as db:
            self.add_associate(db, "WFQ-OPEN", "WF-A-OPEN", contact="9876500011")
            self.add_associate(db, "WFQ-INACTIVE", "WF-A-INACTIVE", status="Inactive", contact="9876500012")
            self.add_associate(db, "WFQ-DONE", "WF-A-DONE", contact="9876500013")
            self.add_associate(db, "WFQ-TODAY", "WF-A-TODAY", contact="9876500014")
            self.add_visitor(db, "VIS-EXPIRED", status="Inactive")
            self.add_event(db, "WFQ-OPEN", "ASSOCIATE", "ENTRY", self.at(self.day, 8))
            self.add_event(db, "WFQ-INACTIVE", "ASSOCIATE", "ENTRY", self.at(self.day, 9))
            self.add_event(db, "WFQ-DONE", "ASSOCIATE", "ENTRY", self.at(self.day, 8))
            self.add_event(db, "WFQ-DONE", "ASSOCIATE", "EXIT", self.at(self.day, 17))
            self.add_event(db, "VIS-EXPIRED", "VISITOR", "ENTRY", self.at(self.day, 10))
            self.add_event(db, "WFQ-TODAY", "ASSOCIATE", "ENTRY", self.at(next_day, 8))
            db.commit()

        now = self.at(next_day, 3, 0)
        self.assertEqual(system_exit.run_due_system_exits(now, dry_run=True, session_factory=self.Session), 3)
        self.assertEqual(system_exit.run_due_system_exits(now, session_factory=self.Session), 3)
        self.assertEqual(system_exit.run_due_system_exits(now, session_factory=self.Session), 0)

        with self.Session() as db:
            rows = self.system_exits(db)
            self.assertEqual([r.person_id for r in rows], ["VIS-EXPIRED", "WFQ-INACTIVE", "WFQ-OPEN"])
            for row in rows:
                self.assertEqual(row.event_type, "EXIT")
                self.assertEqual(row.validation_result, "ACCEPTED")
                self.assertEqual(row.event_date, self.day)
                self.assertIsNone(row.operator_id)
                self.assertTrue(row.remark.startswith(system_exit.SYSTEM_EXIT_REMARK))
                self.assertEqual(row.scan_timestamp.replace(tzinfo=None), now.replace(tzinfo=None))

    def test_not_run_before_business_day_closes(self):
        with self.Session() as db:
            self.add_associate(db, "WFQ-EARLY", "WF-A-EARLY")
            self.add_event(db, "WFQ-EARLY", "ASSOCIATE", "ENTRY", self.at(self.day, 21))
            db.commit()
        before_close = self.at(self.day + timedelta(days=1), 2, 59)
        self.assertEqual(system_exit.run_due_system_exits(before_close, session_factory=self.Session), 0)

    def test_dry_run_does_not_write_and_disabled_system_exit_is_a_noop(self):
        with self.Session() as db:
            self.add_associate(db, "WFQ-DRY", "WF-A-DRY")
            self.add_event(db, "WFQ-DRY", "ASSOCIATE", "ENTRY", self.at(self.day, 9))
            db.commit()
        now = self.at(self.day + timedelta(days=1), 3)
        self.assertEqual(system_exit.run_due_system_exits(now, dry_run=True, session_factory=self.Session), 1)
        with self.Session() as db:
            self.assertEqual(db.query(GateTransaction).filter_by(person_id="WFQ-DRY", event_type="EXIT").count(), 0)
        with patch.object(settings, "system_exit_enabled", False):
            self.assertEqual(system_exit.run_due_system_exits(now, session_factory=self.Session), 0)
        with self.Session() as db:
            self.assertEqual(db.query(GateTransaction).filter_by(person_id="WFQ-DRY", event_type="EXIT").count(), 0)

    def test_concurrent_system_exit_runs_create_one_exit(self):
        with self.Session() as db:
            self.add_associate(db, "WFQ-RACE", "WF-A-RACE")
            self.add_event(db, "WFQ-RACE", "ASSOCIATE", "ENTRY", self.at(self.day, 9))
            db.commit()
        now = self.at(self.day + timedelta(days=1), 3)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(lambda _: system_exit.run_due_system_exits(now, session_factory=self.Session), range(2))
            )
        self.assertEqual(sorted(results), [0, 1])
        with self.Session() as db:
            self.assertEqual(db.query(GateTransaction).filter_by(person_id="WFQ-RACE", event_type="EXIT").count(), 1)

    def test_retired_associate_id_is_treated_as_same_person(self):
        with self.Session() as db:
            associate = self.add_associate(db, "WFQ-NEW", "WF-A-RETIRED")
            db.add(
                AssociateQrCredentialEvent(
                    associate_id=associate.id,
                    action="REPLACED",
                    credential_version=2,
                    previous_associate_id="WFQ-OLD",
                    new_associate_id="WFQ-NEW",
                )
            )
            self.add_event(db, "WFQ-OLD", "ASSOCIATE", "ENTRY", self.at(self.day, 8))
            self.add_event(db, "WFQ-NEW", "ASSOCIATE", "EXIT", self.at(self.day, 17))
            db.commit()
        now = self.at(self.day + timedelta(days=2), 3, 0)
        self.assertEqual(system_exit.run_due_system_exits(now, session_factory=self.Session), 0)

    def test_latest_accepted_entry_after_an_older_exit_is_closed(self):
        with self.Session() as db:
            self.add_associate(db, "WFQ-LATEST", "WF-A-LATEST")
            self.add_event(db, "WFQ-LATEST", "ASSOCIATE", "ENTRY", self.at(self.day, 8))
            self.add_event(db, "WFQ-LATEST", "ASSOCIATE", "EXIT", self.at(self.day, 10))
            self.add_event(db, "WFQ-LATEST", "ASSOCIATE", "ENTRY", self.at(self.day, 18))
            db.commit()
        now = self.at(self.day + timedelta(days=1), 3)
        self.assertEqual(system_exit.run_due_system_exits(now, session_factory=self.Session), 1)
        with self.Session() as db:
            exits = db.query(GateTransaction).filter_by(person_id="WFQ-LATEST", event_type="EXIT").all()
            system_rows = [row for row in exits if row.remark and row.remark.startswith("System Exit")]
            self.assertEqual(len(system_rows), 1)
            self.assertEqual(system_rows[0].scan_timestamp.replace(tzinfo=None), now.replace(tzinfo=None))

    def test_new_day_entry_is_allowed_after_system_exit(self):
        next_day = self.day + timedelta(days=1)
        with self.Session() as db:
            self.add_associate(db, "WFQ-RETURN", "WF-A-RETURN")
            self.add_event(db, "WFQ-RETURN", "ASSOCIATE", "ENTRY", self.at(self.day, 20))
            db.commit()
        system_exit.run_due_system_exits(self.at(next_day, 3), session_factory=self.Session)
        with self.Session() as db:
            with patch.object(gate_service, "now_local", return_value=self.at(next_day, 8)):
                result = gate_service.process_scan(db, "WFQ-RETURN", None)
            self.assertTrue(result.accepted)
            self.assertEqual(result.event_type, "ENTRY")


class ConfigurationTests(unittest.TestCase):
    def test_invalid_site_timezone_fails_instead_of_using_utc(self):
        with patch.object(settings, "site_timezone", "Mars/Olympus_Mons"):
            with self.assertRaises(SiteTimezoneError):
                site_tz()

    def test_ist_alias_resolves(self):
        with patch.object(settings, "site_timezone", "Asia/Kolkata"):
            self.assertEqual(datetime(2026, 1, 1, tzinfo=site_tz()).utcoffset(), timedelta(hours=5, minutes=30))

    def test_gate_policy_validation(self):
        Settings(manual_exit_associate_hour=22, manual_exit_visitor_hour=20, system_exit_hour=3).validate_gate_policy()
        for bad in ({"system_exit_hour": 21}, {"manual_exit_visitor_hour": 2}, {"manual_exit_associate_hour": 24}):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                Settings(**bad).validate_gate_policy()


if __name__ == "__main__":
    unittest.main()
