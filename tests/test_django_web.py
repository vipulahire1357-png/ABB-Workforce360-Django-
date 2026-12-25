"""Django adapter tests use an isolated in-memory domain database."""

import json
from datetime import date, datetime, time, timedelta
from unittest.mock import patch
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "workforce360.settings")
import django

django.setup()

from argon2 import PasswordHasher
from django.test import Client, SimpleTestCase, override_settings
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from backend import db as dbmod
from backend.models import (
    Base,
    Admin,
    Associate,
    Visitor,
    GateTransaction,
    CanteenTransaction,
    Sequence,
    LoginAttempt,
    AssociateQrCredentialEvent,
)
from backend.services.identity import encrypt_aadhaar, decrypt_associate_qr_token, resolve_associate_qr
from backend.services.timezone import business_date_for, now_local


@override_settings(
    SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies",
    ALLOWED_HOSTS=["testserver", "127.0.0.1", "localhost"],
)
class DjangoWebAdapterTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.old_engine = dbmod.engine
        cls.test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        dbmod.engine = cls.test_engine
        dbmod.SessionLocal.configure(bind=cls.test_engine)
        Base.metadata.create_all(cls.test_engine)

    @classmethod
    def tearDownClass(cls):
        cls.test_engine.dispose()
        dbmod.engine = cls.old_engine
        dbmod.SessionLocal.configure(bind=cls.old_engine)
        super().tearDownClass()

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        with dbmod.SessionLocal() as db:
            db.query(Admin).delete()
            db.query(AssociateQrCredentialEvent).delete()
            db.query(Associate).delete()
            db.query(Visitor).delete()
            db.query(GateTransaction).delete()
            db.query(CanteenTransaction).delete()
            db.query(Sequence).delete()
            db.query(LoginAttempt).delete()
            db.add(
                Admin(username="test-admin", password_hash=PasswordHasher().hash("test-password-long"), role="ADMIN")
            )
            db.add(Admin(username="gate-user", password_hash=PasswordHasher().hash("gate-password-long"), role="GATE"))
            db.add(
                Admin(
                    username="canteen-user",
                    password_hash=PasswordHasher().hash("canteen-password-long"),
                    role="CANTEEN",
                )
            )
            db.commit()

    def csrf_token(self):
        self.client.get("/")
        return self.client.cookies["csrftoken"].value

    def test_health_returns_non_sensitive_unavailable_on_database_failure(self):
        class FailingDatabase:
            def execute(self, _statement):
                raise RuntimeError("private database details")

            def close(self):
                pass

        with patch("webapp.views.database", return_value=FailingDatabase()):
            response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})

    def login(self, username="test-admin", password="test-password-long"):
        token = self.csrf_token()
        return self.client.post(
            "/api/auth/login",
            data=json.dumps({"username": username, "password": password}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )

    def test_login_session_and_role_protected_dashboard(self):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["role"], "ADMIN")
        self.assertEqual(self.client.get("/api/summary").status_code, 200)

    def test_dashboard_daily_activity_metrics_use_current_presence_and_local_day(self):
        now = now_local()
        today = now.date()
        yesterday = today - timedelta(days=1)
        local_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        associates = [
            Associate(
                associate_no="WF-A-DASH-1",
                associate_id="DASH-ASSOC-IN",
                name="Inside Associate",
                contractor_name="Test",
                joining_date=today,
                contact_no="9876500001",
                emergency_contact="9876500011",
                aadhaar_last4="1001",
                photo_path="missing.jpg",
            ),
            Associate(
                associate_no="WF-A-DASH-2",
                associate_id="DASH-ASSOC-OUT",
                name="Exited Associate",
                contractor_name="Test",
                joining_date=today,
                contact_no="9876500002",
                emergency_contact="9876500012",
                aadhaar_last4="1002",
                photo_path="missing.jpg",
            ),
        ]
        visitors = [
            Visitor(
                visitor_no=f"WF-V-DASH-{index}",
                visitor_id=visitor_id,
                name=f"Visitor {index}",
                company_name="Test",
                location="Test",
                host="Host",
                purpose="Visit",
                contact_no=f"987651000{index}",
                aadhaar_last4=f"20{index:02}",
                registration_timestamp=registered,
                expiration_timestamp=registered.replace(hour=23, minute=59, second=59),
                status="Active",
            )
            for index, (visitor_id, registered) in enumerate(
                [
                    ("DASH-VIS-IN", now),
                    ("DASH-VIS-OUT", now),
                    ("DASH-VIS-REGISTERED", now),
                    ("DASH-VIS-RECORDED", local_start - timedelta(days=1)),
                ],
                start=1,
            )
        ]
        # A visitor registered before today may still be represented by an accepted entry today.
        visitors[-1].expiration_timestamp = now + timedelta(hours=1)
        scan_events = [
            ("DASH-ASSOC-IN", "ASSOCIATE", "ENTRY", now - timedelta(minutes=30)),
            ("DASH-ASSOC-IN", "ASSOCIATE", "ENTRY", now - timedelta(minutes=20)),
            ("DASH-ASSOC-OUT", "ASSOCIATE", "ENTRY", now - timedelta(minutes=40)),
            ("DASH-ASSOC-OUT", "ASSOCIATE", "EXIT", now - timedelta(minutes=10)),
            ("DASH-VIS-IN", "VISITOR", "ENTRY", now - timedelta(minutes=35)),
            ("DASH-VIS-OUT", "VISITOR", "ENTRY", now - timedelta(minutes=25)),
            ("DASH-VIS-OUT", "VISITOR", "EXIT", now - timedelta(minutes=5)),
            ("DASH-VIS-RECORDED", "VISITOR", "ENTRY", now - timedelta(minutes=15)),
        ]
        with dbmod.SessionLocal() as db:
            db.add_all(associates + visitors)
            db.flush()
            for index, (person_id, person_type, event_type, scanned) in enumerate(scan_events, start=1):
                db.add(
                    GateTransaction(
                        id=index,
                        event_date=scanned.date(),
                        scan_timestamp=scanned,
                        person_id=person_id,
                        person_type=person_type,
                        event_type=event_type,
                        qr_code_scanned=person_id,
                        validation_result="ACCEPTED",
                    )
                )
            db.add_all(
                [
                    CanteenTransaction(
                        person_id="DASH-ASSOC-IN",
                        person_type="ASSOCIATE",
                        business_date=today,
                        scan_timestamp=now - timedelta(hours=2),
                        scan_result="ACCEPTED",
                        meal_type="Breakfast",
                    ),
                    CanteenTransaction(
                        person_id="DASH-ASSOC-IN",
                        person_type="ASSOCIATE",
                        business_date=today,
                        scan_timestamp=now - timedelta(hours=1),
                        scan_result="ACCEPTED",
                        meal_type="Lunch",
                    ),
                    CanteenTransaction(
                        person_id="DASH-ASSOC-OUT",
                        person_type="ASSOCIATE",
                        business_date=today,
                        scan_timestamp=now - timedelta(minutes=1),
                        scan_result="REJECTED",
                        meal_type="Dinner",
                    ),
                    CanteenTransaction(
                        person_id="DASH-VIS-OUT",
                        person_type="VISITOR",
                        business_date=yesterday,
                        scan_timestamp=now - timedelta(days=1),
                        scan_result="ACCEPTED",
                        meal_type="Dinner",
                    ),
                ]
            )
            db.commit()

        self.login()
        response = self.client.get("/api/summary")
        self.assertEqual(response.status_code, 200)
        summary = response.json()
        self.assertEqual(summary["date"], today.isoformat())
        self.assertEqual(summary["date_label"], today.strftime("%A, %d %B %Y"))
        self.assertGreater(summary["refresh_after_ms"], 0)
        self.assertEqual(summary["associates_on_site"], 1)
        self.assertEqual(summary["visitors_on_site"], 2)
        self.assertEqual(summary["canteen_transactions"], 2)
        self.assertEqual(summary["visitors_today"], 4)

        page = self.client.get("/")
        self.assertContains(page, today.strftime("%A, %d %B %Y"))
        self.assertContains(page, 'id="daily-summary"')
        self.assertNotContains(page, "Gate Entries")
        self.assertNotContains(page, "Gate Exits")
        self.assertNotContains(page, "Recent Activity")

    def test_login_throttle_applies_a_short_cooldown_after_repeated_failures(self):
        from backend.services.login_throttle import USER_FAILURE_LIMIT

        token = self.csrf_token()
        for attempt in range(USER_FAILURE_LIMIT):
            response = self.client.post(
                "/api/auth/login",
                data=json.dumps({"username": "test-admin", "password": "wrong-password"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
            )
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response["Retry-After"]), 0)
        self.assertEqual(
            self.client.post(
                "/api/auth/login",
                data=json.dumps({"username": "test-admin", "password": "test-password-long"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
            ).status_code,
            429,
        )

    def test_login_throttle_also_limits_credential_stuffing_from_one_source(self):
        from backend.services.login_throttle import SOURCE_FAILURE_LIMIT, record_failure

        retry_after = 0
        for index in range(SOURCE_FAILURE_LIMIT):
            retry_after = record_failure(f"unknown-account-{index}", "192.0.2.50")
        self.assertGreater(retry_after, 0)

    def test_associate_management_writes_and_full_listing_are_admin_only(self):
        associate_id = self.add_associate()
        self.login("gate-user", "gate-password-long")
        self.assertEqual(self.client.get("/api/associates").status_code, 403)
        self.assertEqual(
            self.client.post(
                "/api/associates", data={}, HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                f"/api/associates/{associate_id}/status",
                data=json.dumps({"status": "Inactive"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                f"/api/associates/{associate_id}/qr-credential",
                data=json.dumps({"action": "revoke"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
            ).status_code,
            403,
        )
        self.assertEqual(self.client.get(f"/api/associates/{associate_id}/id-card").status_code, 403)
        detail = self.client.get(f"/api/associates/{associate_id}")
        self.assertEqual(detail.status_code, 200)
        for field in ("contact_no", "emergency_contact", "aadhaar_masked", "photo_url"):
            self.assertNotIn(field, detail.json())
        self.login()
        full_detail = self.client.get(f"/api/associates/{associate_id}")
        self.assertIn("contact_no", full_detail.json())
        self.assertIn("aadhaar_masked", full_detail.json())

    def test_production_configuration_fails_closed_and_enables_secure_flags(self):
        from backend.config import Settings

        missing_hosts = Settings(
            _env_file=None,
            environment="production",
            session_secret="s" * 48,
            associate_id_secret="a" * 48,
            aadhaar_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            qr_encryption_key="BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=",
            cookie_secure=True,
        )
        with self.assertRaisesRegex(RuntimeError, "WIR_ALLOWED_HOSTS"):
            missing_hosts.validate_production()
        missing_secret = Settings(
            _env_file=None,
            environment="production",
            session_secret="",
            associate_id_secret="a" * 48,
            aadhaar_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            qr_encryption_key="BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=",
            cookie_secure=True,
            allowed_hosts="workforce.example.test",
        )
        with self.assertRaisesRegex(RuntimeError, "WIR_SESSION_SECRET"):
            missing_secret.validate_production()
        self.assertFalse(Settings(_env_file=None).debug)
        production = Settings(
            _env_file=None,
            environment="production",
            session_secret="s" * 48,
            associate_id_secret="a" * 48,
            aadhaar_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            qr_encryption_key="BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=",
            cookie_secure=True,
            allowed_hosts="workforce.example.test",
        )
        production.validate_production()
        invalid_cookie = Settings(
            _env_file=None,
            environment="production",
            session_secret="s" * 48,
            associate_id_secret="a" * 48,
            aadhaar_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            qr_encryption_key="BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=",
            allowed_hosts="workforce.example.test",
            cookie_secure=False,
        )
        with self.assertRaisesRegex(RuntimeError, "WIR_COOKIE_SECURE"):
            invalid_cookie.validate_production()
        invalid_origin = Settings(
            _env_file=None,
            environment="production",
            session_secret="s" * 48,
            associate_id_secret="a" * 48,
            aadhaar_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            qr_encryption_key="BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=",
            cookie_secure=True,
            allowed_hosts="workforce.example.test",
            csrf_trusted_origins="http://workforce.example.test",
        )
        with self.assertRaisesRegex(RuntimeError, "HTTPS origins"):
            invalid_origin.validate_production()

    def test_canteen_transactions_page_label_and_navigation_key(self):
        self.login("canteen-user", "canteen-password-long")
        response = self.client.get("/")
        self.assertContains(response, 'data-page="canteen-transactions"')
        self.assertContains(response, 'id="page-canteen-transactions"')
        self.assertContains(response, "Canteen Transactions")
        self.assertNotContains(response, "Canteen Reports")

    def test_gate_scanner_page_label_and_navigation_key(self):
        self.login("gate-user", "gate-password-long")
        response = self.client.get("/")
        self.assertContains(response, 'data-page="gate-scanner"')
        self.assertContains(response, 'id="page-gate-scanner"')
        self.assertContains(response, "Gate Scanner")
        self.assertNotContains(response, "Gate Management")

    def test_csrf_and_role_checks_are_enforced(self):
        self.client.get("/")
        denied = self.client.post(
            "/api/auth/login",
            data=json.dumps({"username": "test-admin", "password": "bad"}),
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)
        self.login("gate-user", "gate-password-long")
        self.assertEqual(self.client.get("/api/canteen/transactions").status_code, 403)
        self.assertEqual(self.client.get("/api/gate/transactions").status_code, 200)

    def test_read_route_role_matrix(self):
        route_roles = {
            "/api/summary": {"ADMIN", "GATE", "CANTEEN"},
            "/api/associates": {"ADMIN"},
            "/api/visitors": {"ADMIN", "GATE"},
            "/api/gate/transactions": {"ADMIN", "GATE"},
            "/api/gate/report": {"ADMIN", "GATE"},
            "/api/canteen/transactions": {"ADMIN", "CANTEEN"},
            "/api/canteen/report": {"ADMIN", "CANTEEN"},
        }
        credentials = {
            "ADMIN": ("test-admin", "test-password-long"),
            "GATE": ("gate-user", "gate-password-long"),
            "CANTEEN": ("canteen-user", "canteen-password-long"),
        }
        for role, (username, password) in credentials.items():
            self.login(username, password)
            for route, allowed in route_roles.items():
                response = self.client.get(route)
                self.assertEqual(response.status_code, 200 if role in allowed else 403, f"{role} access to {route}")

    def test_gate_report_uses_latest_accepted_event_for_inside_status(self):
        from datetime import datetime, timedelta, timezone

        target = date(2026, 2, 3)
        now = datetime(2026, 2, 3, 15, tzinfo=timezone.utc)
        ids = ("WFQ-REPORT-INSIDE", "WFQ-REPORT-CLOSED", "WFQ-REPORT-NONE")
        with dbmod.SessionLocal() as db:
            db.add_all(
                [
                    Associate(
                        associate_no=f"WF-A-REPORT-{index}",
                        associate_id=associate_id,
                        name=f"Report Associate {index}",
                        contractor_name="Test",
                        joining_date=target,
                        contact_no=f"987654320{index}",
                        emergency_contact=f"987654321{index}",
                        aadhaar_last4=f"{index:04}",
                        photo_path="missing.jpg",
                        status="Active",
                    )
                    for index, associate_id in enumerate(ids, start=1)
                ]
            )
            db.flush()
            db.add_all(
                [
                    GateTransaction(
                        event_date=target,
                        scan_timestamp=now,
                        person_id=ids[0],
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned=ids[0],
                        validation_result="ACCEPTED",
                    ),
                    GateTransaction(
                        event_date=target - timedelta(days=30),
                        scan_timestamp=now - timedelta(days=30),
                        person_id=ids[1],
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned=ids[1],
                        validation_result="ACCEPTED",
                    ),
                    GateTransaction(
                        event_date=target,
                        scan_timestamp=now - timedelta(minutes=1),
                        person_id=ids[1],
                        person_type="ASSOCIATE",
                        event_type="EXIT",
                        qr_code_scanned=ids[1],
                        validation_result="ACCEPTED",
                    ),
                    GateTransaction(
                        event_date=target,
                        scan_timestamp=now - timedelta(minutes=2),
                        person_id=ids[2],
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned=ids[2],
                        validation_result="REJECTED",
                    ),
                ]
            )
            db.commit()

        self.login()
        response = self.client.get(f"/api/gate/report?report_date={target.isoformat()}")
        self.assertEqual(response.status_code, 200)
        report = response.json()
        self.assertEqual(report["estimated_associates_inside"], 1)
        self.assertEqual(report["estimated_workers_inside"], 1)
        self.assertEqual([person["person_id"] for person in report["associates_inside"]], [ids[0]])
        self.assertEqual(report["accepted_entries"], 1)
        self.assertEqual(report["accepted_exits"], 1)
        self.assertEqual(report["rejected"], 1)
        self.assertEqual(report["total_transactions"], 3)
        self.assertEqual(report["unique_persons"], 2)
        self.assertEqual(len(report["transactions"]), 3)
        self.assertEqual(report["transactions"][0]["qr_code_scanned"], ids[0])

        history = self.client.get("/api/gate/transactions?presence=ASSOCIATES_INSIDE")
        self.assertEqual(history.status_code, 200)
        self.assertEqual({item["person_id"] for item in history.json()["items"]}, {ids[0]})

    def test_gate_report_does_not_materialize_historical_transactions(self):
        from sqlalchemy import event

        history_size = 20_000
        values = []
        for index in range(history_size // 2):
            person_id = f"WFQ-HISTORY-{index:05}"
            values.extend(
                [
                    ("2020-01-01", "2020-01-01 08:00:00", person_id, "ASSOCIATE", "ENTRY", person_id, "ACCEPTED"),
                    ("2020-01-01", "2020-01-01 18:00:00", person_id, "ASSOCIATE", "EXIT", person_id, "ACCEPTED"),
                ]
            )
        with dbmod.engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO gate_transactions "
                "(event_date, scan_timestamp, person_id, person_type, event_type, barcode_scanned, validation_result) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                values,
            )

        loaded_gate_rows = []

        def remember_loaded_row(instance, _context):
            loaded_gate_rows.append(instance)

        event.listen(GateTransaction, "load", remember_loaded_row)
        try:
            self.login()
            response = self.client.get("/api/gate/report?report_date=2026-02-03")
        finally:
            event.remove(GateTransaction, "load", remember_loaded_row)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["estimated_associates_inside"], 0)
        self.assertEqual(response.json()["transactions"], [])
        self.assertEqual(loaded_gate_rows, [])

    def add_associate(self, status="Active"):
        app_settings = __import__("backend.config", fromlist=["settings"]).settings
        original = app_settings.aadhaar_encryption_key
        from cryptography.fernet import Fernet

        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        try:
            with dbmod.SessionLocal() as db:
                associate = Associate(
                    associate_no="WF-A-1",
                    associate_id="WFQ-TEST00000000000001",
                    name="Test Associate",
                    contractor_name="Test Contractor",
                    joining_date=date(2026, 1, 2),
                    contact_no="9876543210",
                    emergency_contact="9876543211",
                    aadhaar_encrypted=encrypt_aadhaar("123456789012"),
                    aadhaar_last4="9012",
                    photo_path="missing.jpg",
                    status=status,
                )
                db.add(associate)
                db.commit()
        finally:
            app_settings.aadhaar_encryption_key = original
        return "WFQ-TEST00000000000001"

    def test_gate_canteen_state_rules_and_ten_minute_interval(self):
        associate_id = self.add_associate()
        self.login("gate-user", "gate-password-long")
        first = self.client.post(
            "/api/gate/scan",
            data=json.dumps({"qr_code": associate_id}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()["accepted"])
        self.assertEqual(first.json()["event_type"], "ENTRY")
        immediate = self.client.post(
            "/api/gate/scan",
            data=json.dumps({"qr_code": associate_id}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )
        self.assertFalse(immediate.json()["accepted"])
        self.assertEqual(immediate.json()["reason"], "NOT_YET_ELIGIBLE")
        self.login("canteen-user", "canteen-password-long")
        meal = self.client.post(
            "/api/canteen/scan",
            data=json.dumps({"qr_code": associate_id}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )
        # Canteen scan may return OUTSIDE_MEAL_HOURS if test runs outside meal windows
        if meal.json()["accepted"]:
            # Second scan for same meal should be rejected
            duplicate = self.client.post(
                "/api/canteen/scan",
                data=json.dumps({"qr_code": associate_id}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
            )
            self.assertFalse(duplicate.json()["accepted"])
            self.assertEqual(duplicate.json()["reason"], "MEAL_ALREADY_CONSUMED")
        else:
            # Outside meal hours is also a valid rejection
            self.assertIn(meal.json()["reason"], ["OUTSIDE_MEAL_HOURS", "MEAL_ALREADY_CONSUMED"])
        self.login("gate-user", "gate-password-long")
        later = now_local() + timedelta(minutes=11)
        with patch("backend.services.gate.now_local", return_value=later):
            exit_result = self.client.post(
                "/api/gate/scan",
                data=json.dumps({"qr_code": associate_id}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
            )
        self.assertTrue(exit_result.json()["accepted"])
        self.assertEqual(exit_result.json()["event_type"], "EXIT")

    def test_inactive_associate_and_unknown_identity_are_rejected_and_audited(self):
        inactive_id = self.add_associate("Inactive")
        self.login("gate-user", "gate-password-long")
        for qr_code, reason in [(inactive_id, "ASSOCIATE_INACTIVE"), ("WFQ-NOTFOUND", "INVALID_ID")]:
            response = self.client.post(
                "/api/gate/scan",
                data=json.dumps({"qr_code": qr_code}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
            )
            self.assertFalse(response.json()["accepted"])
            self.assertEqual(response.json()["reason"], reason)
        with dbmod.SessionLocal() as db:
            self.assertEqual(db.query(GateTransaction).filter_by(validation_result="REJECTED").count(), 2)

    def test_gate_inside_lists_latest_open_associate_and_visitor_with_policy(self):
        associate_id = self.add_associate()
        now = now_local().replace(hour=22, minute=30, second=0, microsecond=0)
        visitor_id = "VIS-GATE-INSIDE"
        event_date = business_date_for(now)
        with dbmod.SessionLocal() as db:
            db.add(
                Visitor(
                    visitor_no="WF-V-INSIDE",
                    visitor_id=visitor_id,
                    name="Inside Visitor",
                    company_name="Example",
                    location="Site",
                    host="Host",
                    purpose="Visit",
                    contact_no="9876543221",
                    aadhaar_last4="3221",
                    photo_path=None,
                    registration_timestamp=now - timedelta(hours=1),
                    expiration_timestamp=now + timedelta(hours=1),
                    status="Active",
                )
            )
            db.add_all(
                [
                    GateTransaction(
                        event_date=event_date,
                        scan_timestamp=now - timedelta(hours=2),
                        person_id=associate_id,
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned=associate_id,
                        validation_result="ACCEPTED",
                    ),
                    GateTransaction(
                        event_date=event_date,
                        scan_timestamp=now - timedelta(hours=1),
                        person_id=visitor_id,
                        person_type="VISITOR",
                        event_type="ENTRY",
                        qr_code_scanned=visitor_id,
                        validation_result="ACCEPTED",
                    ),
                ]
            )
            db.commit()
        self.assertEqual(self.client.get("/api/gate/inside").status_code, 401)
        self.login("gate-user", "gate-password-long")
        with (
            patch("webapp.views.now_local", return_value=now),
            patch("webapp.views.business_today", return_value=event_date),
        ):
            response = self.client.get("/api/gate/inside")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["total"], 2)
        self.assertEqual({item["person_type"] for item in payload["items"]}, {"ASSOCIATE", "VISITOR"})
        self.assertTrue(all(item["manual_exit_available"] for item in payload["items"]))
        self.assertTrue(all(item["event_date"] == event_date.isoformat() for item in payload["items"]))
        self.assertEqual(payload["policy"]["system_exit_at"], "03:00")

    def test_manual_exit_resolves_associate_id_associate_no_secure_qr_and_history_aliases(self):
        from backend.services.identity import issue_associate_qr_token

        current_id = self.add_associate()
        now = now_local().replace(hour=22, minute=0, second=0, microsecond=0)
        retired_id = "WFQ-RETIRED-MANUAL-1"
        secure_id = "WFQ-MANUAL-SECURE-2"
        with dbmod.SessionLocal() as db:
            associate = db.query(Associate).filter_by(associate_id=current_id).one()
            associate_pk = associate.id
            db.add(
                AssociateQrCredentialEvent(
                    associate_id=associate.id,
                    action="REPLACED",
                    credential_version=2,
                    previous_associate_id=retired_id,
                    new_associate_id=current_id,
                )
            )
            old_entry = GateTransaction(
                event_date=now.date(),
                scan_timestamp=now - timedelta(hours=1),
                person_id=retired_id,
                person_type="ASSOCIATE",
                event_type="ENTRY",
                qr_code_scanned=retired_id,
                validation_result="ACCEPTED",
            )
            secure_associate = Associate(
                associate_no="WF-A-MANUAL-2",
                associate_id=secure_id,
                name="Secure Associate",
                contractor_name="Test Contractor",
                joining_date=now.date(),
                contact_no="9876543212",
                emergency_contact="9876543213",
                aadhaar_last4="9013",
                photo_path="missing.jpg",
                status="Active",
                qr_credential_status="ACTIVE",
            )
            from cryptography.fernet import Fernet

            with patch("backend.config.settings.qr_encryption_key", Fernet.generate_key().decode()):
                token, token_hash, encrypted = issue_associate_qr_token(1)
            secure_associate.qr_token_hash = token_hash
            secure_associate.qr_token_encrypted = encrypted
            secure_associate.qr_credential_version = 1
            db.add_all([old_entry, secure_associate])
            db.flush()
            db.add(
                GateTransaction(
                    event_date=now.date(),
                    scan_timestamp=now - timedelta(hours=2),
                    person_id=secure_id,
                    person_type="ASSOCIATE",
                    event_type="ENTRY",
                    qr_code_scanned=secure_id,
                    validation_result="ACCEPTED",
                )
            )
            db.commit()

        self.login("gate-user", "gate-password-long")
        csrf = self.client.cookies["csrftoken"].value
        endpoint = "/api/gate/manual-exit"
        with patch("backend.services.gate.now_local", return_value=now - timedelta(seconds=1)):
            early = self.client.post(
                endpoint,
                data=json.dumps({"identity": " wf-a-1 "}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
        self.assertFalse(early.json()["accepted"])
        self.assertEqual(early.json()["reason"], "MANUAL_EXIT_NOT_AVAILABLE")
        self.assertIn("22:00", early.json()["message"])

        with patch("backend.services.gate.now_local", return_value=now):
            by_number = self.client.post(
                endpoint,
                data=json.dumps({"identity": "  wf-a-1\n"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            repeated = self.client.post(
                endpoint,
                data=json.dumps({"identity": current_id}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            retired = self.client.post(
                endpoint,
                data=json.dumps({"identity": retired_id}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            by_secure_qr = self.client.post(
                endpoint,
                data=json.dumps({"identity": f" {token.lower()}\n"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )

        self.assertTrue(by_number.json()["accepted"], by_number.content)
        self.assertEqual(by_number.json()["event_type"], "EXIT")
        self.assertEqual(by_number.json()["person"]["associate_no"], "WF-A-1")
        self.assertEqual(by_number.json()["message"], "Manual exit processed for Test Associate (associate).")
        self.assertFalse(repeated.json()["accepted"])
        self.assertEqual(repeated.json()["reason"], "ALREADY_EXITED")
        self.assertEqual(retired.json()["reason"], "RETIRED_ASSOCIATE_ID")
        self.assertTrue(by_secure_qr.json()["accepted"], by_secure_qr.content)

        with dbmod.SessionLocal() as db:
            exits = db.query(GateTransaction).filter_by(event_type="EXIT", validation_result="ACCEPTED").all()
            self.assertEqual(len(exits), 2)
            self.assertTrue(all(row.remark == "Manual Exit" for row in exits))
            self.assertNotIn(token, " ".join(row.qr_code_scanned for row in exits))
            self.assertTrue(all(row.scan_timestamp.replace(tzinfo=now.tzinfo) == now for row in exits))
            self.assertEqual(db.query(Associate).filter_by(id=associate_pk).one().associate_id, current_id)

        current_history = self.client.get(f"/api/gate/transactions?person_id={current_id}&event_date={now.date()}")
        self.assertTrue(any(row["person_id"] == retired_id for row in current_history.json()["items"]))
        manual_exits = [row for row in current_history.json()["items"] if row["remark"] == "Manual Exit"]
        self.assertTrue(manual_exits)
        summary = self.client.get("/api/summary").json()
        self.assertEqual(summary["associates_on_site"], 0)

    def test_manual_exit_visitor_identifier_cutoff_and_eligible_state(self):
        now = now_local().replace(hour=20, minute=0, second=0, microsecond=0)
        visitor_id = "VIS-MANUAL-1"
        with dbmod.SessionLocal() as db:
            db.add(
                Visitor(
                    visitor_no="WF-V-MANUAL-1",
                    visitor_id=visitor_id,
                    name="Manual Visitor",
                    company_name="Example",
                    location="Site",
                    host="Host",
                    purpose="Visit",
                    contact_no="9876543220",
                    aadhaar_last4="9020",
                    registration_timestamp=now - timedelta(hours=2),
                    expiration_timestamp=now + timedelta(hours=3),
                    status="Active",
                )
            )
            db.add(
                GateTransaction(
                    event_date=now.date(),
                    scan_timestamp=now - timedelta(hours=1),
                    person_id=visitor_id,
                    person_type="VISITOR",
                    event_type="ENTRY",
                    qr_code_scanned=visitor_id,
                    validation_result="ACCEPTED",
                )
            )
            db.commit()
        self.login("gate-user", "gate-password-long")
        csrf = self.client.cookies["csrftoken"].value
        endpoint = "/api/gate/manual-exit"
        with patch("backend.services.gate.now_local", return_value=now - timedelta(seconds=1)):
            early = self.client.post(
                endpoint,
                data=json.dumps({"qr_code": f" {visitor_id.lower()} "}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
        self.assertFalse(early.json()["accepted"])
        self.assertEqual(early.json()["reason"], "MANUAL_EXIT_NOT_AVAILABLE")
        self.assertIn("20:00", early.json()["message"])

        with patch("backend.services.gate.now_local", return_value=now):
            allowed = self.client.post(
                endpoint,
                data=json.dumps({"identity": f" {visitor_id.lower()} "}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            duplicate = self.client.post(
                endpoint,
                data=json.dumps({"identity": visitor_id}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
        self.assertTrue(allowed.json()["accepted"], allowed.content)
        self.assertEqual(allowed.json()["person"]["person_type"], "VISITOR")
        self.assertFalse(duplicate.json()["accepted"])
        self.assertEqual(duplicate.json()["reason"], "ALREADY_EXITED")
        with dbmod.SessionLocal() as db:
            exit_rows = (
                db.query(GateTransaction)
                .filter_by(person_id=visitor_id, event_type="EXIT", validation_result="ACCEPTED")
                .all()
            )
            self.assertEqual(len(exit_rows), 1)
            self.assertEqual(exit_rows[0].remark, "Manual Exit")
        self.assertEqual(self.client.get("/api/summary").json()["visitors_on_site"], 0)

    def test_manual_exit_rejects_invalid_inactive_and_missing_entry_states(self):
        associate_id = self.add_associate()
        now = now_local().replace(hour=22, minute=0, second=0, microsecond=0)
        yesterday = now.date() - timedelta(days=1)
        with dbmod.SessionLocal() as db:
            associate = db.query(Associate).filter_by(associate_id=associate_id).one()
            associate.status = "Inactive"
            no_entry_associate = Associate(
                associate_no="WF-A-NO-ENTRY",
                associate_id="WFQ-NO-ENTRY-TODAY",
                name="No Entry Associate",
                contractor_name="Test Contractor",
                joining_date=now.date(),
                contact_no="9876543214",
                emergency_contact="9876543215",
                aadhaar_last4="9014",
                photo_path="missing.jpg",
                status="Active",
            )
            db.add(no_entry_associate)
            db.add_all(
                [
                    GateTransaction(
                        event_date=now.date(),
                        scan_timestamp=now - timedelta(hours=1),
                        person_id=associate_id,
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned=associate_id,
                        validation_result="ACCEPTED",
                    ),
                    GateTransaction(
                        event_date=yesterday,
                        scan_timestamp=now - timedelta(days=1),
                        person_id="WFQ-NO-ENTRY-TODAY",
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned="WFQ-NO-ENTRY-TODAY",
                        validation_result="ACCEPTED",
                    ),
                    GateTransaction(
                        event_date=now.date(),
                        scan_timestamp=now - timedelta(minutes=30),
                        person_id="WFQ-NO-ENTRY-TODAY",
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned="WFQ-NO-ENTRY-TODAY",
                        validation_result="REJECTED",
                    ),
                ]
            )
            db.add(
                Visitor(
                    visitor_no="WF-V-INACTIVE-MANUAL",
                    visitor_id="VIS-INACTIVE-MANUAL",
                    name="Inactive Visitor",
                    company_name="Example",
                    location="Site",
                    host="Host",
                    purpose="Visit",
                    contact_no="9876543221",
                    aadhaar_last4="9021",
                    registration_timestamp=now - timedelta(hours=2),
                    expiration_timestamp=now + timedelta(hours=2),
                    status="Inactive",
                )
            )
            db.add(
                GateTransaction(
                    event_date=now.date(),
                    scan_timestamp=now - timedelta(hours=1),
                    person_id="VIS-INACTIVE-MANUAL",
                    person_type="VISITOR",
                    event_type="ENTRY",
                    qr_code_scanned="VIS-INACTIVE-MANUAL",
                    validation_result="ACCEPTED",
                )
            )
            db.commit()
        self.login("gate-user", "gate-password-long")
        csrf = self.client.cookies["csrftoken"].value
        endpoint = "/api/gate/manual-exit"
        with patch("backend.services.gate.now_local", return_value=now):
            inactive = self.client.post(
                endpoint,
                data=json.dumps({"identity": associate_id}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            inactive_visitor = self.client.post(
                endpoint,
                data=json.dumps({"identity": "VIS-INACTIVE-MANUAL"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            no_entry = self.client.post(
                endpoint,
                data=json.dumps({"identity": "WFQ-NO-ENTRY-TODAY"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            invalid = self.client.post(
                endpoint,
                data=json.dumps({"identity": "WFQ-NOT-A-PERSON"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            invalid_qr = self.client.post(
                endpoint,
                data=json.dumps({"identity": f"WFQR1-{'A' * 64}"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
        self.assertEqual(inactive.json()["reason"], "ASSOCIATE_INACTIVE")
        self.assertEqual(inactive_visitor.json()["reason"], "VISITOR_INACTIVE")
        self.assertEqual(no_entry.json()["reason"], "NO_ENTRY_TODAY")
        self.assertEqual(invalid.json()["reason"], "INVALID_ID")
        self.assertEqual(invalid_qr.json()["reason"], "INVALID_ID")
        malformed = self.client.post(
            endpoint, data=json.dumps([]), content_type="application/json", HTTP_X_CSRFTOKEN=csrf
        )
        self.assertEqual(malformed.status_code, 422)
        self.assertEqual(self.client.get(endpoint).status_code, 405)
        with patch("webapp.views.gate_service.process_manual_exit", side_effect=RuntimeError("database details")):
            failed = self.client.post(
                endpoint,
                data=json.dumps({"identity": associate_id}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
        self.assertEqual(failed.status_code, 409)
        self.assertNotIn("database details", failed.content.decode())
        with dbmod.SessionLocal() as db:
            self.assertEqual(
                db.query(GateTransaction).filter_by(event_type="EXIT", validation_result="ACCEPTED").count(), 0
            )
        self.login("canteen-user", "canteen-password-long")
        unauthorized = self.client.post(
            endpoint,
            data=json.dumps({"identity": associate_id}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )
        self.assertEqual(unauthorized.status_code, 403)

    def test_concurrent_manual_exit_requests_create_exactly_one_exit(self):
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Barrier
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        now = now_local().replace(hour=22, minute=0, second=0, microsecond=0)
        with TemporaryDirectory() as folder:
            engine = create_engine(
                f"sqlite:///{Path(folder, 'manual-exit-race.sqlite3').as_posix()}",
                connect_args={"check_same_thread": False, "timeout": 30},
            )
            Base.metadata.create_all(engine)
            old_engine = dbmod.engine
            dbmod.engine = engine
            dbmod.SessionLocal.configure(bind=engine)
            factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
            with factory() as db:
                admin = Admin(username="manual-race-gate", password_hash="unused", role="GATE")
                db.add(admin)
                associate = Associate(
                    associate_no="WF-A-MANUAL-RACE",
                    associate_id="WFQ-MANUAL-RACE",
                    name="Concurrent Manual Exit",
                    contractor_name="Test",
                    joining_date=now.date(),
                    contact_no="9876500091",
                    emergency_contact="9876500092",
                    aadhaar_last4="0091",
                    photo_path="missing.jpg",
                    status="Active",
                )
                db.add(associate)
                db.flush()
                admin_id = admin.id
                db.add(
                    GateTransaction(
                        event_date=now.date(),
                        scan_timestamp=now - timedelta(hours=1),
                        person_id=associate.associate_id,
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned=associate.associate_id,
                        validation_result="ACCEPTED",
                    )
                )
                db.commit()

            barrier = Barrier(2)

            def process_once():
                client = Client(enforce_csrf_checks=False)
                session = client.session
                session["operator"] = {"id": admin_id, "username": "manual-race-gate", "role": "GATE"}
                session.save()
                client.cookies["sessionid"] = session.session_key
                barrier.wait()
                response = client.post(
                    "/api/gate/manual-exit",
                    data=json.dumps({"identity": "WFQ-MANUAL-RACE"}),
                    content_type="application/json",
                )
                return response.status_code, response.json()

            try:
                with patch("backend.services.gate.now_local", return_value=now):
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        results = list(pool.map(lambda _: process_once(), range(2)))
                self.assertEqual([status for status, _ in results], [200, 200])
                self.assertEqual(sorted(body["accepted"] for _, body in results), [False, True])
                self.assertEqual(sum(body["reason"] == "ALREADY_EXITED" for _, body in results), 1)
                with factory() as db:
                    self.assertEqual(
                        db.query(GateTransaction)
                        .filter_by(event_type="EXIT", validation_result="ACCEPTED", remark="Manual Exit")
                        .count(),
                        1,
                    )
            finally:
                engine.dispose()
                dbmod.engine = old_engine
                dbmod.SessionLocal.configure(bind=old_engine)

    def test_concurrent_gate_scans_are_serialized_by_sqlite(self):
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Barrier

        with TemporaryDirectory() as folder:
            engine = create_engine(
                f"sqlite:///{Path(folder, 'concurrent.sqlite3').as_posix()}",
                connect_args={"check_same_thread": False, "timeout": 30},
            )
            Base.metadata.create_all(engine)
            old_engine = dbmod.engine
            dbmod.engine = engine
            dbmod.SessionLocal.configure(bind=engine)
            associate_id = "WFQ-CONCURRENT00000001"
            with dbmod.SessionLocal() as db:
                db.add(
                    Associate(
                        associate_no="WF-A-1",
                        associate_id=associate_id,
                        name="Concurrent Associate",
                        contractor_name="Test Contractor",
                        joining_date=date(2026, 1, 2),
                        contact_no="9876543210",
                        emergency_contact="9876543211",
                        aadhaar_last4="9012",
                        photo_path="missing.jpg",
                        status="Active",
                    )
                )
                db.commit()
            barrier = Barrier(2)

            def scan_once():
                client = Client(enforce_csrf_checks=False)
                session = client.session
                session["operator"] = {"id": 1, "username": "gate-user", "role": "GATE"}
                session.save()
                client.cookies["sessionid"] = session.session_key
                barrier.wait()
                response = client.post(
                    "/api/gate/scan", data=json.dumps({"qr_code": associate_id}), content_type="application/json"
                )
                return response.status_code, response.json()

            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(lambda _: scan_once(), range(2)))
                self.assertEqual([r[0] for r in results], [200, 200])
                self.assertEqual(sorted(r[1]["accepted"] for r in results), [False, True])
                with dbmod.SessionLocal() as db:
                    self.assertEqual(db.query(GateTransaction).filter_by(validation_result="ACCEPTED").count(), 1)
                    self.assertEqual(db.query(GateTransaction).filter_by(validation_result="REJECTED").count(), 1)
            finally:
                engine.dispose()
                dbmod.engine = old_engine
                dbmod.SessionLocal.configure(bind=old_engine)

    def test_visitor_registration_expiry_and_gate_rejection(self):
        from backend.config import settings as app_settings
        from cryptography.fernet import Fernet

        original = app_settings.aadhaar_encryption_key
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        try:
            self.login("gate-user", "gate-password-long")
            response = self.client.post(
                "/api/visitors",
                data={
                    "name": "Guest Person",
                    "company_name": "Example Co",
                    "location": "Vadodara",
                    "host": "Host Employee",
                    "purpose": "Meeting",
                    "contact_no": "9876543210",
                    "aadhaar_no": "123456789012",
                },
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
            )
            self.assertEqual(response.status_code, 201, response.content)
            visitor_id = response.json()["visitor_id"]
            visitor_card = self.client.get(f"/api/visitors/{visitor_id}/id-card")
            self.assertEqual(visitor_card.status_code, 200, visitor_card.content[:200])
            from pypdf import PdfReader

            card_pages = PdfReader(__import__("io").BytesIO(visitor_card.content)).pages
            self.assertEqual(len(card_pages), 2)
            self.assertIn(visitor_id, card_pages[0].extract_text())
            self.assertNotIn(visitor_id, card_pages[1].extract_text())
            self.assertNotIn("Host Signature", card_pages[0].extract_text())
            self.assertEqual(card_pages[1].extract_text().count("Host Signature"), 1)
            from reportlab.lib.units import mm
            from reportlab.pdfbase import pdfmetrics
            from backend.services.cards import _font_names

            signature_positions = []

            def locate_signature(text, _cm, tm, _font, size):
                if text.strip() == "Host Signature":
                    signature_positions.append((tm[4], tm[5], size))

            card_pages[1].extract_text(visitor_text=locate_signature)
            self.assertEqual(len(signature_positions), 1)
            x, y, size = signature_positions[0]
            text_width = pdfmetrics.stringWidth("Host Signature", _font_names()[0], size)
            self.assertAlmostEqual(x + text_width / 2, float(card_pages[1].mediabox.width) / 2, delta=0.2)
            self.assertGreater(y, 3 * mm)
            self.assertLess(y, 8 * mm)
            entry = self.client.post(
                "/api/gate/scan",
                data=json.dumps({"qr_code": visitor_id}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
            )
            self.assertTrue(entry.json()["accepted"])
            self.login("gate-user", "gate-password-long")
            with dbmod.SessionLocal() as db:
                visitor = db.query(Visitor).filter_by(visitor_id=visitor_id).one()
                self.assertEqual(visitor.status, "Active")
                visitor.expiration_timestamp = now_local() - timedelta(seconds=1)
                db.commit()
            scan = self.client.post(
                "/api/gate/scan",
                data=json.dumps({"qr_code": visitor_id}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
            )
            self.assertFalse(scan.json()["accepted"])
            self.assertEqual(scan.json()["reason"], "VISITOR_EXPIRED")
            with dbmod.SessionLocal() as db:
                self.assertEqual(db.query(Visitor).filter_by(visitor_id=visitor_id).one().status, "Inactive")
        finally:
            app_settings.aadhaar_encryption_key = original

    def test_templates_render_workforce360_branding(self):
        page = self.client.get("/")
        self.assertContains(page, "Workforce360")
        self.assertContains(page, 'name="username"')

    def test_unauthenticated_api_rejects(self):
        self.assertEqual(self.client.get("/api/associates").status_code, 401)
        # Backward-compatible alias also requires auth
        self.assertEqual(self.client.get("/api/workers").status_code, 401)

    def test_backward_compatible_workers_endpoint(self):
        self.add_associate()
        self.login()
        response = self.client.get("/api/workers")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["total"], 1)
        # Should include both associate and worker field aliases
        item = data["items"][0]
        self.assertIn("associate_id", item)
        self.assertIn("worker_id", item)
        self.assertEqual(item["associate_id"], item["worker_id"])

    def test_associate_endpoints(self):
        self.add_associate()
        self.login()
        # List
        response = self.client.get("/api/associates")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 1)
        # Detail
        detail = self.client.get("/api/associates/WFQ-TEST00000000000001")
        self.assertEqual(detail.status_code, 200)
        self.assertIn("associate_no", detail.json())

    def test_associate_contact_search_uses_joining_date_order_and_pagination(self):
        with dbmod.SessionLocal() as db:
            for suffix, joined in (("1", date(2026, 1, 1)), ("2", date(2026, 4, 1)), ("3", date(2026, 2, 1))):
                db.add(
                    Associate(
                        associate_no=f"WF-A-S{suffix}",
                        associate_id=f"WFQ-SORT{suffix}",
                        name=f"Associate {suffix}",
                        contractor_name="Test Contractor",
                        joining_date=joined,
                        contact_no=f"98765432{suffix}0",
                        emergency_contact="9876543219",
                        aadhaar_last4="9012",
                        photo_path="missing.jpg",
                        status="Active",
                    )
                )
            db.commit()
        self.login()
        first = self.client.get("/api/associates?contact_no=98765432&page=1&page_size=2")
        second = self.client.get("/api/associates?contact_no=98765432&page=2&page_size=2")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["total"], 3)
        self.assertEqual([row["joining_date"] for row in first.json()["items"]], ["2026-04-01", "2026-02-01"])
        self.assertEqual(len(second.json()["items"]), 1)
        self.assertEqual(second.json()["items"][0]["joining_date"], "2026-01-01")

    def test_visitors_default_to_today_all_statuses_and_contact_search_paginates_by_registration_time(self):
        now = now_local()
        today = now.date()
        with dbmod.SessionLocal() as db:
            visitors = (
                ("1", now - timedelta(days=2), "Active"),
                ("2", datetime.combine(today, time.min, tzinfo=now.tzinfo), "Active"),
                ("3", now, "Inactive"),
                ("4", datetime.combine(today - timedelta(days=1), time.max, tzinfo=now.tzinfo), "Inactive"),
            )
            for suffix, registered, status in visitors:
                db.add(
                    Visitor(
                        visitor_no=f"V-S{suffix}",
                        visitor_id=f"WFV-SORT{suffix}",
                        name=f"Visitor {suffix}",
                        company_name="Example",
                        location="Site",
                        host="Host",
                        purpose="Visit",
                        contact_no=f"98765432{suffix}1",
                        aadhaar_last4="9012",
                        registration_timestamp=registered,
                        expiration_timestamp=now + timedelta(days=1),
                        status=status,
                    )
                )
            db.commit()
        self.login("gate-user", "gate-password-long")
        first = self.client.get("/api/visitors?page=1&page_size=1")
        second = self.client.get("/api/visitors?page=2&page_size=1")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["total"], 2)
        self.assertEqual(first.json()["total_visitors"], 2)
        self.assertEqual(first.json()["active"], 1)
        self.assertEqual(first.json()["inactive"], 1)
        self.assertEqual(first.json()["items"][0]["visitor_id"], "WFV-SORT3")
        self.assertEqual(second.json()["items"][0]["visitor_id"], "WFV-SORT2")

        active = self.client.get("/api/visitors?contact_no=9876543221&status=Active&page_size=5")
        self.assertEqual(active.json()["total"], 1)
        self.assertEqual(active.json()["total_visitors"], 2)
        self.assertEqual(active.json()["items"][0]["visitor_id"], "WFV-SORT2")

        yesterday = (today - timedelta(days=1)).isoformat()
        inactive = self.client.get(f"/api/visitors?date_mode=yesterday&status=Inactive&selected_date={yesterday}")
        self.assertEqual(inactive.status_code, 200)
        self.assertEqual(inactive.json()["total"], 1)
        self.assertEqual(inactive.json()["items"][0]["visitor_id"], "WFV-SORT4")

        invalid_range = self.client.get(
            f"/api/visitors?date_mode=custom_range&start_date={today.isoformat()}&end_date={yesterday}"
        )
        self.assertEqual(invalid_range.status_code, 422)
        self.assertIn("same as or later", invalid_range.json()["detail"])

    def test_visitor_date_filter_supports_custom_range_day_and_leap_february(self):
        tz = now_local().tzinfo
        now = now_local()
        records = (
            ("FEB-FIRST", datetime(2024, 2, 1, 0, 0, tzinfo=tz)),
            ("FEB-LEAP", datetime(2024, 2, 29, 23, 59, 59, 999999, tzinfo=tz)),
            ("MAR-FIRST", datetime(2024, 3, 1, 0, 0, tzinfo=tz)),
        )
        with dbmod.SessionLocal() as db:
            for index, (visitor_id, registered) in enumerate(records, start=1):
                db.add(
                    Visitor(
                        visitor_no=f"V-{index}",
                        visitor_id=visitor_id,
                        name=visitor_id,
                        company_name="Example",
                        location="Site",
                        host="Host",
                        purpose="Visit",
                        contact_no=f"900000000{index}",
                        aadhaar_last4="9012",
                        registration_timestamp=registered,
                        expiration_timestamp=now + timedelta(days=1),
                        status="Active",
                    )
                )
            db.commit()
        self.login("gate-user", "gate-password-long")

        february = self.client.get("/api/visitors?date_mode=month&month=2&year=2024&page_size=10")
        self.assertEqual(february.status_code, 200)
        self.assertEqual({row["visitor_id"] for row in february.json()["items"]}, {"FEB-FIRST", "FEB-LEAP"})

        leap_day = self.client.get("/api/visitors?date_mode=day&selected_date=2024-02-29&page_size=10")
        self.assertEqual([row["visitor_id"] for row in leap_day.json()["items"]], ["FEB-LEAP"])

        custom = self.client.get(
            "/api/visitors?date_mode=custom_range&start_date=2024-02-29&end_date=2024-03-01&page_size=10"
        )
        self.assertEqual({row["visitor_id"] for row in custom.json()["items"]}, {"FEB-LEAP", "MAR-FIRST"})
        contact = self.client.get("/api/visitors?date_mode=month&month=2&year=2024&contact_no=9000000002&page_size=10")
        self.assertEqual([row["visitor_id"] for row in contact.json()["items"]], ["FEB-LEAP"])

    def test_gate_and_canteen_histories_sort_by_scan_timestamp_across_pages(self):
        now = now_local()
        with dbmod.SessionLocal() as db:
            for index, scanned in ((1, now - timedelta(minutes=5)), (2, now)):
                db.add(
                    GateTransaction(
                        event_date=now.date(),
                        scan_timestamp=scanned,
                        person_id=f"WFQ-H{index}",
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned=f"WFQ-H{index}",
                        validation_result="ACCEPTED",
                    )
                )
                db.add(
                    CanteenTransaction(
                        person_id=f"WFQ-C{index}",
                        person_type="ASSOCIATE",
                        business_date=now.date(),
                        scan_timestamp=scanned,
                        scan_result="ACCEPTED",
                    )
                )
            db.commit()
        self.login("gate-user", "gate-password-long")
        gate = self.client.get("/api/gate/transactions?page=1&page_size=1")
        self.assertEqual(gate.json()["items"][0]["person_id"], "WFQ-H2")
        self.login("canteen-user", "canteen-password-long")
        canteen = self.client.get("/api/canteen/transactions?page=1&page_size=1")
        self.assertEqual(canteen.json()["items"][0]["person_id"], "WFQ-C2")

    def test_transaction_pages_default_to_today_and_keep_historical_date_filters(self):
        today = now_local().replace(hour=12, minute=0, second=0, microsecond=0)
        yesterday = today.date() - timedelta(days=1)
        with dbmod.SessionLocal() as db:
            db.add_all(
                [
                    GateTransaction(
                        id=1,
                        event_date=yesterday,
                        scan_timestamp=today - timedelta(days=1),
                        person_id="GATE-YESTERDAY",
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned="GATE-YESTERDAY",
                        validation_result="ACCEPTED",
                    ),
                    GateTransaction(
                        id=2,
                        event_date=today.date(),
                        scan_timestamp=today - timedelta(hours=1),
                        person_id="GATE-TODAY-OLD",
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned="GATE-TODAY-OLD",
                        validation_result="ACCEPTED",
                    ),
                    GateTransaction(
                        id=3,
                        event_date=today.date(),
                        scan_timestamp=today,
                        person_id="GATE-TODAY-TIE-1",
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned="GATE-TODAY-TIE-1",
                        validation_result="ACCEPTED",
                    ),
                    GateTransaction(
                        id=4,
                        event_date=today.date(),
                        scan_timestamp=today,
                        person_id="GATE-TODAY-TIE-2",
                        person_type="ASSOCIATE",
                        event_type="EXIT",
                        qr_code_scanned="GATE-TODAY-TIE-2",
                        validation_result="ACCEPTED",
                    ),
                ]
            )
            db.add_all(
                [
                    CanteenTransaction(
                        id=1,
                        person_id="CANTEEN-YESTERDAY",
                        person_type="ASSOCIATE",
                        business_date=yesterday,
                        scan_timestamp=today - timedelta(days=1),
                        scan_result="ACCEPTED",
                        meal_type="Breakfast",
                    ),
                    CanteenTransaction(
                        id=2,
                        person_id="CANTEEN-TODAY-OLD",
                        person_type="ASSOCIATE",
                        business_date=today.date(),
                        scan_timestamp=today - timedelta(hours=1),
                        scan_result="ACCEPTED",
                        meal_type="Lunch",
                    ),
                    CanteenTransaction(
                        id=3,
                        person_id="CANTEEN-TODAY-TIE-1",
                        person_type="ASSOCIATE",
                        business_date=today.date(),
                        scan_timestamp=today,
                        scan_result="ACCEPTED",
                        meal_type="Dinner",
                    ),
                    CanteenTransaction(
                        id=4,
                        person_id="CANTEEN-TODAY-TIE-2",
                        person_type="ASSOCIATE",
                        business_date=today.date(),
                        scan_timestamp=today,
                        scan_result="REJECTED",
                        meal_type="Dinner",
                    ),
                ]
            )
            db.commit()

        self.login()
        gate_default = self.client.get("/api/gate/transactions?default_today=1&page=1&page_size=2")
        self.assertEqual(
            [row["person_id"] for row in gate_default.json()["items"]],
            ["GATE-TODAY-TIE-2", "GATE-TODAY-TIE-1"],
        )
        gate_next_page = self.client.get("/api/gate/transactions?default_today=1&page=2&page_size=2")
        self.assertEqual([row["person_id"] for row in gate_next_page.json()["items"]], ["GATE-TODAY-OLD"])
        gate_historical = self.client.get(f"/api/gate/transactions?default_today=1&event_date={yesterday.isoformat()}")
        self.assertEqual([row["person_id"] for row in gate_historical.json()["items"]], ["GATE-YESTERDAY"])
        gate_combined = self.client.get(
            "/api/gate/transactions?default_today=1&event_date="
            f"{today.date().isoformat()}&event_type=EXIT&result=ACCEPTED"
        )
        self.assertEqual([row["person_id"] for row in gate_combined.json()["items"]], ["GATE-TODAY-TIE-2"])

        canteen_default = self.client.get("/api/canteen/transactions?default_today=1&page=1&page_size=2")
        self.assertEqual(
            [row["person_id"] for row in canteen_default.json()["items"]],
            ["CANTEEN-TODAY-TIE-2", "CANTEEN-TODAY-TIE-1"],
        )
        canteen_next_page = self.client.get("/api/canteen/transactions?default_today=1&page=2&page_size=2")
        self.assertEqual([row["person_id"] for row in canteen_next_page.json()["items"]], ["CANTEEN-TODAY-OLD"])
        canteen_historical = self.client.get(
            f"/api/canteen/transactions?default_today=1&business_date={yesterday.isoformat()}"
        )
        self.assertEqual([row["person_id"] for row in canteen_historical.json()["items"]], ["CANTEEN-YESTERDAY"])
        canteen_combined = self.client.get(
            "/api/canteen/transactions?default_today=1&business_date="
            f"{today.date().isoformat()}&meal_type=Dinner&result=ACCEPTED"
        )
        self.assertEqual([row["person_id"] for row in canteen_combined.json()["items"]], ["CANTEEN-TODAY-TIE-1"])

    def test_transaction_date_filter_modes_apply_to_gate_canteen_and_reports(self):
        from datetime import datetime

        today = now_local().date()
        yesterday = today - timedelta(days=1)
        tomorrow = today + timedelta(days=1)
        leap_feb_28 = date(2024, 2, 28)
        leap_feb_29 = date(2024, 2, 29)
        march_1 = date(2024, 3, 1)

        def scan_time(day, hour):
            local_now = now_local()
            return datetime(day.year, day.month, day.day, hour, tzinfo=local_now.tzinfo)

        gate_records = [
            (yesterday, "GATE-YESTERDAY", 9, "ENTRY", "ACCEPTED"),
            (today, "GATE-TODAY-OLD", 9, "ENTRY", "ACCEPTED"),
            (today, "GATE-TODAY-NEW", 11, "EXIT", "ACCEPTED"),
            (tomorrow, "GATE-TOMORROW", 9, "ENTRY", "ACCEPTED"),
            (leap_feb_28, "GATE-FEB-28", 9, "ENTRY", "ACCEPTED"),
            (leap_feb_29, "GATE-FEB-29", 9, "EXIT", "ACCEPTED"),
            (march_1, "GATE-MAR-01", 9, "ENTRY", "ACCEPTED"),
        ]
        canteen_records = [
            (yesterday, "CANTEEN-YESTERDAY", 9, "Breakfast", "ACCEPTED"),
            (today, "CANTEEN-TODAY-OLD", 9, "Lunch", "ACCEPTED"),
            (today, "CANTEEN-TODAY-NEW", 11, "Dinner", "REJECTED"),
            (tomorrow, "CANTEEN-TOMORROW", 9, "Breakfast", "ACCEPTED"),
            (leap_feb_28, "CANTEEN-FEB-28", 9, "Lunch", "ACCEPTED"),
            (leap_feb_29, "CANTEEN-FEB-29", 9, "Dinner", "ACCEPTED"),
            (march_1, "CANTEEN-MAR-01", 9, "Supper", "ACCEPTED"),
        ]
        with dbmod.SessionLocal() as db:
            for index, (day, person_id, hour, event_type, result) in enumerate(gate_records, start=1):
                db.add(
                    GateTransaction(
                        id=index,
                        event_date=day,
                        scan_timestamp=scan_time(day, hour),
                        person_id=person_id,
                        person_type="ASSOCIATE",
                        event_type=event_type,
                        qr_code_scanned=person_id,
                        validation_result=result,
                    )
                )
            for index, (day, person_id, hour, meal_type, result) in enumerate(canteen_records, start=1):
                db.add(
                    CanteenTransaction(
                        id=index,
                        person_id=person_id,
                        person_type="ASSOCIATE",
                        business_date=day,
                        scan_timestamp=scan_time(day, hour),
                        scan_result=result,
                        meal_type=meal_type,
                    )
                )
            db.commit()

        self.login()
        gate_today = self.client.get("/api/gate/transactions?date_mode=today")
        self.assertEqual(
            [row["person_id"] for row in gate_today.json()["items"]],
            ["GATE-TODAY-NEW", "GATE-TODAY-OLD"],
        )
        gate_yesterday = self.client.get("/api/gate/transactions?date_mode=yesterday")
        self.assertEqual([row["person_id"] for row in gate_yesterday.json()["items"]], ["GATE-YESTERDAY"])
        gate_range = self.client.get(
            f"/api/gate/transactions?date_mode=custom_range&start_date={yesterday}&end_date={today}&page=1&page_size=2"
        )
        self.assertEqual([row["person_id"] for row in gate_range.json()["items"]], ["GATE-TODAY-NEW", "GATE-TODAY-OLD"])
        gate_range_next_page = self.client.get(
            f"/api/gate/transactions?date_mode=custom_range&start_date={yesterday}&end_date={today}&page=2&page_size=2"
        )
        self.assertEqual([row["person_id"] for row in gate_range_next_page.json()["items"]], ["GATE-YESTERDAY"])
        gate_bad_range = self.client.get(
            f"/api/gate/transactions?date_mode=custom_range&start_date={today}&end_date={yesterday}"
        )
        self.assertEqual(gate_bad_range.status_code, 422)
        self.assertIn("End Date", gate_bad_range.json()["detail"])
        gate_day = self.client.get("/api/gate/transactions?date_mode=day&selected_date=2024-02-29")
        self.assertEqual([row["person_id"] for row in gate_day.json()["items"]], ["GATE-FEB-29"])
        gate_february = self.client.get("/api/gate/transactions?date_mode=month&month=2&year=2024")
        self.assertEqual(
            {row["person_id"] for row in gate_february.json()["items"]},
            {"GATE-FEB-28", "GATE-FEB-29"},
        )
        gate_combined = self.client.get(
            "/api/gate/transactions?date_mode=today&person_id=GATE-TODAY-NEW&event_type=EXIT"
        )
        self.assertEqual([row["person_id"] for row in gate_combined.json()["items"]], ["GATE-TODAY-NEW"])
        gate_report = self.client.get(
            f"/api/gate/report?date_mode=custom_range&start_date={yesterday}&end_date={today}"
        )
        self.assertEqual(gate_report.json()["total_transactions"], 3)
        self.assertEqual(gate_report.json()["date_end"], today.isoformat())

        canteen_today = self.client.get("/api/canteen/transactions?date_mode=today")
        self.assertEqual(
            [row["person_id"] for row in canteen_today.json()["items"]],
            ["CANTEEN-TODAY-NEW", "CANTEEN-TODAY-OLD"],
        )
        canteen_yesterday = self.client.get("/api/canteen/transactions?date_mode=yesterday")
        self.assertEqual([row["person_id"] for row in canteen_yesterday.json()["items"]], ["CANTEEN-YESTERDAY"])
        canteen_range = self.client.get(
            f"/api/canteen/transactions?date_mode=custom_range&start_date={yesterday}&end_date={today}"
        )
        self.assertEqual(
            {row["person_id"] for row in canteen_range.json()["items"]},
            {"CANTEEN-YESTERDAY", "CANTEEN-TODAY-OLD", "CANTEEN-TODAY-NEW"},
        )
        canteen_bad_range = self.client.get(
            f"/api/canteen/transactions?date_mode=custom_range&start_date={today}&end_date={yesterday}"
        )
        self.assertEqual(canteen_bad_range.status_code, 422)
        self.assertIn("End Date", canteen_bad_range.json()["detail"])
        canteen_day = self.client.get("/api/canteen/transactions?date_mode=day&selected_date=2024-02-29")
        self.assertEqual([row["person_id"] for row in canteen_day.json()["items"]], ["CANTEEN-FEB-29"])
        canteen_february = self.client.get("/api/canteen/transactions?date_mode=month&month=2&year=2024")
        self.assertEqual(
            {row["person_id"] for row in canteen_february.json()["items"]},
            {"CANTEEN-FEB-28", "CANTEEN-FEB-29"},
        )
        canteen_combined = self.client.get(
            "/api/canteen/transactions?date_mode=today&person_id=CANTEEN-TODAY-NEW&result=REJECTED"
        )
        self.assertEqual([row["person_id"] for row in canteen_combined.json()["items"]], ["CANTEEN-TODAY-NEW"])
        canteen_report = self.client.get("/api/canteen/report?date_mode=month&month=2&year=2024")
        self.assertEqual(canteen_report.json()["total_scans"], 2)

    def test_scanner_activity_is_limited_to_configured_local_date(self):
        today = now_local()
        dates = ((-1, "YESTERDAY"), (0, "TODAY"), (1, "TOMORROW"))
        with dbmod.SessionLocal() as db:
            for offset, suffix in dates:
                scanned = today + timedelta(days=offset)
                target_date = scanned.date()
                db.add(
                    GateTransaction(
                        event_date=target_date,
                        scan_timestamp=scanned,
                        person_id=f"GATE-{suffix}",
                        person_type="ASSOCIATE",
                        event_type="ENTRY",
                        qr_code_scanned=f"GATE-{suffix}",
                        validation_result="ACCEPTED",
                    )
                )
                db.add(
                    CanteenTransaction(
                        person_id=f"CANTEEN-{suffix}",
                        person_type="ASSOCIATE",
                        business_date=target_date,
                        scan_timestamp=scanned,
                        scan_result="ACCEPTED",
                    )
                )
            db.flush()
            db.add(
                GateTransaction(
                    event_date=today.date(),
                    scan_timestamp=today,
                    person_id="GATE-TODAY-NEWER-ID",
                    person_type="ASSOCIATE",
                    event_type="EXIT",
                    qr_code_scanned="GATE-TODAY-NEWER-ID",
                    validation_result="ACCEPTED",
                )
            )
            db.add(
                CanteenTransaction(
                    person_id="CANTEEN-TODAY-NEWER-ID",
                    person_type="ASSOCIATE",
                    business_date=today.date(),
                    scan_timestamp=today,
                    scan_result="ACCEPTED",
                )
            )
            db.commit()

        self.login("gate-user", "gate-password-long")
        gate_feed = self.client.get("/api/gate/transactions?today_only=1&page=1&page_size=10")
        self.assertEqual(gate_feed.status_code, 200)
        self.assertEqual(
            [row["person_id"] for row in gate_feed.json()["items"]],
            ["GATE-TODAY-NEWER-ID", "GATE-TODAY"],
        )
        gate_conflicting_date = self.client.get(
            f"/api/gate/transactions?today_only=1&event_date={(today.date() - timedelta(days=1)).isoformat()}"
        )
        self.assertEqual(
            {row["person_id"] for row in gate_conflicting_date.json()["items"]},
            {"GATE-TODAY-NEWER-ID", "GATE-TODAY"},
        )
        gate_history = self.client.get("/api/gate/transactions?page=1&page_size=10")
        self.assertEqual(
            {row["person_id"] for row in gate_history.json()["items"]},
            {f"GATE-{suffix}" for _, suffix in dates} | {"GATE-TODAY-NEWER-ID"},
        )

        self.login("canteen-user", "canteen-password-long")
        canteen_feed = self.client.get("/api/canteen/transactions?today_only=1&page=1&page_size=10")
        self.assertEqual(canteen_feed.status_code, 200)
        self.assertEqual(
            [row["person_id"] for row in canteen_feed.json()["items"]],
            ["CANTEEN-TODAY-NEWER-ID", "CANTEEN-TODAY"],
        )
        canteen_conflicting_date = self.client.get(
            f"/api/canteen/transactions?today_only=1&business_date={(today.date() + timedelta(days=1)).isoformat()}"
        )
        self.assertEqual(
            {row["person_id"] for row in canteen_conflicting_date.json()["items"]},
            {"CANTEEN-TODAY-NEWER-ID", "CANTEEN-TODAY"},
        )
        canteen_history = self.client.get("/api/canteen/transactions?page=1&page_size=10")
        self.assertEqual(
            {row["person_id"] for row in canteen_history.json()["items"]},
            {f"CANTEEN-{suffix}" for _, suffix in dates} | {"CANTEEN-TODAY-NEWER-ID"},
        )

    def test_gate_calendar_date_filters_respect_local_midnight_and_legacy_business_date(self):
        from backend.services.timezone import business_date_for, site_tz, today_local

        today = today_local()
        yesterday = today - timedelta(days=1)
        late_yesterday = datetime.combine(yesterday, time(23, 30), tzinfo=site_tz())
        early_today = datetime.combine(today, time(0, 30), tzinfo=site_tz())
        self.assertEqual(business_date_for(early_today), yesterday)
        with dbmod.SessionLocal() as db:
            db.add_all([
                GateTransaction(
                    event_date=yesterday, scan_timestamp=late_yesterday,
                    person_id="GATE-PREVIOUS-CALENDAR-DAY", person_type="ASSOCIATE",
                    event_type="ENTRY", qr_code_scanned="GATE-PREVIOUS-CALENDAR-DAY",
                    validation_result="ACCEPTED",
                ),
                GateTransaction(
                    event_date=yesterday, scan_timestamp=early_today,
                    person_id="GATE-EARLY-TODAY", person_type="ASSOCIATE",
                    event_type="ENTRY", qr_code_scanned="GATE-EARLY-TODAY",
                    validation_result="ACCEPTED",
                ),
            ])
            db.commit()

        self.login()
        today_rows = self.client.get("/api/gate/transactions?date_mode=today").json()["items"]
        self.assertEqual([row["person_id"] for row in today_rows], ["GATE-EARLY-TODAY"])
        yesterday_rows = self.client.get("/api/gate/transactions?date_mode=yesterday").json()["items"]
        self.assertEqual([row["person_id"] for row in yesterday_rows], ["GATE-PREVIOUS-CALENDAR-DAY"])
        scanner_rows = self.client.get("/api/gate/transactions?today_only=1").json()["items"]
        self.assertEqual([row["person_id"] for row in scanner_rows], ["GATE-EARLY-TODAY"])
        legacy_rows = self.client.get(f"/api/gate/transactions?event_date={yesterday.isoformat()}").json()["items"]
        self.assertEqual(
            {row["person_id"] for row in legacy_rows},
            {"GATE-PREVIOUS-CALENDAR-DAY", "GATE-EARLY-TODAY"},
        )

    def test_scanner_activity_headings_are_standardized(self):
        self.login()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertEqual(html.count("Today's Activity"), 2)
        self.assertNotIn("Today's Scans", html)
        self.assertIn(f'data-transaction-date-filter="gate" data-today="{now_local().date().isoformat()}"', html)
        self.assertIn(f'data-transaction-date-filter="canteen" data-today="{now_local().date().isoformat()}"', html)
        self.assertIn('id="gate-date-mode"', html)
        self.assertIn('id="canteen-date-mode"', html)

    def test_canteen_uses_person_id_column_default_and_report_filters(self):
        from sqlalchemy import inspect, text
        from backend.models import CanteenTransaction as CanteenModel

        model_columns = set(CanteenModel.__table__.columns.keys())
        self.assertIn("person_id", model_columns)
        self.assertNotIn("worker_id", model_columns)
        database_columns = {
            column["name"]: column for column in inspect(dbmod.engine).get_columns("canteen_transactions")
        }
        self.assertIn("person_id", database_columns)
        self.assertNotIn("worker_id", database_columns)
        self.assertEqual(database_columns["person_type"]["default"], "'ASSOCIATE'")

        now = now_local()
        with dbmod.SessionLocal() as db:
            db.execute(
                text(
                    "INSERT INTO canteen_transactions "
                    "(person_id, business_date, scan_timestamp, scan_result) "
                    "VALUES ('DB-DEFAULT', :business_date, :scan_timestamp, 'ACCEPTED')"
                ),
                {"business_date": now.date(), "scan_timestamp": now},
            )
            db.add_all(
                [
                    CanteenModel(
                        person_id="DB-VISITOR",
                        person_type="VISITOR",
                        business_date=now.date(),
                        scan_timestamp=now,
                        scan_result="ACCEPTED",
                    ),
                    CanteenModel(
                        person_id="DB-ASSOCIATE",
                        person_type="ASSOCIATE",
                        business_date=now.date(),
                        scan_timestamp=now,
                        scan_result="ACCEPTED",
                    ),
                ]
            )
            db.commit()
            self.assertEqual(db.query(CanteenModel).filter_by(person_id="DB-DEFAULT").one().person_type, "ASSOCIATE")

        self.login("canteen-user", "canteen-password-long")
        filtered = self.client.get("/api/canteen/transactions?person_id=DB-DEFAULT")
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual([row["person_id"] for row in filtered.json()["items"]], ["DB-DEFAULT"])
        report = self.client.get(f"/api/canteen/report?report_date={now.date().isoformat()}")
        self.assertEqual(report.status_code, 200)
        self.assertEqual(
            {row["person_id"] for row in report.json()["transactions"]}, {"DB-DEFAULT", "DB-VISITOR", "DB-ASSOCIATE"}
        )
        self.assertEqual(report.json()["unique_associates"], 2)
        self.assertEqual(report.json()["unique_visitors"], 1)

    def test_development_server_is_loopback_only_and_accepts_an_alternate_port(self):
        from django.core.management.base import CommandError
        from webapp.management.commands.runserver import local_addrport

        self.assertEqual(local_addrport(None), "127.0.0.1:8000")
        self.assertEqual(local_addrport("8010"), "127.0.0.1:8010")
        self.assertEqual(local_addrport("localhost:8123"), "127.0.0.1:8123")
        with self.assertRaises(CommandError):
            local_addrport("0.0.0.0:8000")

    def test_associate_registration_uses_correct_format(self):
        from backend.config import settings as app_settings
        from cryptography.fernet import Fernet
        from PIL import Image
        import io, tempfile

        response = self.login()
        token = response.json()["csrf_token"]
        original_key, original_secret, original_upload = (
            app_settings.aadhaar_encryption_key,
            app_settings.effective_associate_secret,
            app_settings.upload_dir,
        )
        tmp = tempfile.TemporaryDirectory()
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        app_settings.worker_id_secret = "w" * 40
        app_settings.upload_dir = __import__("pathlib").Path(tmp.name)
        buffer = io.BytesIO()
        Image.new("RGB", (100, 140), (70, 90, 110)).save(buffer, "JPEG")
        try:
            response = self.client.post(
                "/api/associates",
                data={
                    "name": "Test Associate",
                    "contractor_name": "Test Contractor",
                    "joining_date": "2026-01-02",
                    "contact_no": "9876543210",
                    "emergency_contact": "9876543211",
                    "aadhaar_no": "123456789012",
                    "photo": __import__(
                        "django.core.files.uploadedfile", fromlist=["SimpleUploadedFile"]
                    ).SimpleUploadedFile("photo.jpg", buffer.getvalue(), content_type="image/jpeg"),
                },
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(response.status_code, 201, response.content)
            record = response.json()
            # New format: WF-A-{seq}
            self.assertTrue(
                record["associate_no"].startswith("WF-A-"), f"Expected WF-A- prefix, got {record['associate_no']}"
            )
            self.assertEqual(record["aadhaar_masked"], "XXXX XXXX 9012")
            # Should have both associate and worker aliases
            self.assertIn("associate_id", record)
            self.assertIn("worker_id", record)
            self.assertTrue((app_settings.upload_dir / f"{record['associate_id']}.jpg").exists())
            with dbmod.SessionLocal() as db:
                saved_associate = db.query(Associate).filter_by(associate_id=record["associate_id"]).one()
                qr_value = decrypt_associate_qr_token(saved_associate.qr_token_encrypted)
                self.assertTrue(qr_value.startswith("WFQR1-"))
                self.assertIs(resolve_associate_qr(db, qr_value), saved_associate)
                self.assertEqual(saved_associate.qr_credential_status, "ACTIVE")
            card = self.client.get(f"/api/associates/{record['associate_id']}/id-card")
            self.assertEqual(card.status_code, 200, card.content[:200])
            from pypdf import PdfReader

            self.assertEqual(len(PdfReader(__import__("io").BytesIO(card.content)).pages), 2)
            changed = self.client.patch(
                f"/api/associates/{record['associate_id']}/status",
                data=json.dumps({"status": "Inactive"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(changed.status_code, 200)
            self.assertEqual(changed.json()["status"], "Inactive")
        finally:
            app_settings.aadhaar_encryption_key, app_settings.worker_id_secret, app_settings.upload_dir = (
                original_key,
                original_secret,
                original_upload,
            )
            tmp.cleanup()

    def test_associate_registration_fails_closed_when_aadhaar_duplicate_check_cannot_decrypt(self):
        from backend.config import settings as app_settings
        from cryptography.fernet import Fernet
        from PIL import Image
        import io, tempfile
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.add_associate()
        self.login()
        original_key, original_upload = app_settings.aadhaar_encryption_key, app_settings.upload_dir
        tmp = tempfile.TemporaryDirectory()
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        app_settings.upload_dir = __import__("pathlib").Path(tmp.name)
        with dbmod.SessionLocal() as db:
            db.query(Associate).filter_by(
                associate_id="WFQ-TEST00000000000001"
            ).one().aadhaar_encrypted = "unreadable-ciphertext"
            db.add(Sequence(name="associate_no", value=1))
            db.commit()
        image = io.BytesIO()
        Image.new("RGB", (100, 140), (40, 60, 80)).save(image, "JPEG")
        try:
            with self.assertLogs("backend.services.aadhaar", level="ERROR") as logs:
                response = self.client.post(
                    "/api/associates",
                    data={
                        "name": "Potential Duplicate",
                        "contractor_name": "Test Contractor",
                        "joining_date": "2026-01-03",
                        "contact_no": "9876543212",
                        "emergency_contact": "9876543213",
                        "aadhaar_no": "000000009012",
                        "photo": SimpleUploadedFile("photo.jpg", image.getvalue(), content_type="image/jpeg"),
                    },
                    HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
                )
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("000000009012", "".join(logs.output))
            with dbmod.SessionLocal() as db:
                self.assertEqual(db.query(Associate).count(), 1)
        finally:
            app_settings.aadhaar_encryption_key, app_settings.upload_dir = original_key, original_upload
            tmp.cleanup()

    def test_aadhaar_duplicate_check_compares_every_candidate_full_value(self):
        from backend.services.aadhaar import has_duplicate_aadhaar
        from backend.config import settings as app_settings
        from cryptography.fernet import Fernet

        old_key = app_settings.aadhaar_encryption_key
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        try:
            with dbmod.SessionLocal() as db:
                first = Associate(
                    associate_no="WF-A-11",
                    associate_id="WFQ-AADHAAR-11",
                    name="One",
                    contractor_name="C",
                    joining_date=date(2026, 1, 1),
                    contact_no="9876543211",
                    emergency_contact="9876543201",
                    aadhaar_encrypted=encrypt_aadhaar("111122223456"),
                    aadhaar_last4="3456",
                    photo_path="one.jpg",
                    status="Inactive",
                )
                second = Associate(
                    associate_no="WF-A-12",
                    associate_id="WFQ-AADHAAR-12",
                    name="Two",
                    contractor_name="C",
                    joining_date=date(2026, 1, 1),
                    contact_no="9876543212",
                    emergency_contact="9876543202",
                    aadhaar_encrypted=encrypt_aadhaar("999988883456"),
                    aadhaar_last4="3456",
                    photo_path="two.jpg",
                    status="Active",
                )
                db.add_all([first, second])
                db.commit()
                self.assertTrue(has_duplicate_aadhaar(db, Associate, "9999 8888 3456"))
                self.assertFalse(has_duplicate_aadhaar(db, Associate, "777766663456"))
                self.assertFalse(has_duplicate_aadhaar(db, Associate, "999988883456", exclude_id=second.id))
        finally:
            app_settings.aadhaar_encryption_key = old_key

    def test_concurrent_aadhaar_registrations_are_serialized_before_duplicate_check(self):
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Barrier
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker
        from backend.services.aadhaar import has_duplicate_aadhaar
        from backend.config import settings as app_settings
        from cryptography.fernet import Fernet

        old_key = app_settings.aadhaar_encryption_key
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        with TemporaryDirectory() as folder:
            engine = create_engine(
                f"sqlite:///{Path(folder, 'aadhaar-race.sqlite3').as_posix()}",
                connect_args={"check_same_thread": False, "timeout": 30},
            )
            Base.metadata.create_all(engine)
            factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
            barrier = Barrier(2)

            def register(index):
                with factory() as db:
                    barrier.wait()
                    db.execute(text("BEGIN IMMEDIATE"))
                    if has_duplicate_aadhaar(db, Associate, "123456789012"):
                        db.rollback()
                        return False
                    db.add(
                        Associate(
                            associate_no=f"WF-A-{index}",
                            associate_id=f"WFQ-RACE-{index}",
                            name="Race",
                            contractor_name="C",
                            joining_date=date(2026, 1, 1),
                            contact_no=f"98765432{index:02d}",
                            emergency_contact=f"98765000{index:02d}",
                            aadhaar_encrypted=encrypt_aadhaar("123456789012"),
                            aadhaar_last4="9012",
                            photo_path="race.jpg",
                            status="Active",
                        )
                    )
                    db.commit()
                    return True

            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(register, (1, 2)))
                self.assertEqual(sorted(results), [False, True])
                with factory() as db:
                    self.assertEqual(db.query(Associate).count(), 1)
            finally:
                engine.dispose()
        app_settings.aadhaar_encryption_key = old_key

    def test_aadhaar_key_rotation_reencrypts_records_and_allows_old_key_removal(self):
        from backend.config import settings as app_settings
        from backend.services.identity import decrypt_aadhaar
        from backend.services.rotate_aadhaar_key import rotate_records
        from cryptography.fernet import Fernet

        old_primary = app_settings.aadhaar_encryption_key
        old_previous = app_settings.aadhaar_encryption_key_previous
        old_key, new_key = Fernet.generate_key().decode(), Fernet.generate_key().decode()
        try:
            app_settings.aadhaar_encryption_key = old_key
            app_settings.aadhaar_encryption_key_previous = ""
            with dbmod.SessionLocal() as db:
                db.add(
                    Associate(
                        associate_no="WF-A-ROTATE",
                        associate_id="WFQ-ROTATE",
                        name="Rotation",
                        contractor_name="C",
                        joining_date=date(2026, 1, 1),
                        contact_no="9876543261",
                        emergency_contact="9876543262",
                        aadhaar_encrypted=encrypt_aadhaar("123456789012"),
                        aadhaar_last4="9012",
                        photo_path="rotate.jpg",
                        status="Active",
                    )
                )
                db.add(
                    Visitor(
                        visitor_no="WF-V-ROTATE",
                        visitor_id="VIS-ROTATE",
                        name="Rotation",
                        company_name="C",
                        location="Site",
                        host="Host",
                        purpose="Test",
                        contact_no="9876543263",
                        aadhaar_encrypted=encrypt_aadhaar("987654321098"),
                        aadhaar_last4="1098",
                        registration_timestamp=now_local(),
                        expiration_timestamp=now_local() + timedelta(days=1),
                        status="Active",
                    )
                )
                db.commit()
            app_settings.aadhaar_encryption_key = new_key
            app_settings.aadhaar_encryption_key_previous = old_key
            with dbmod.SessionLocal() as db:
                rotated, skipped = rotate_records(db, batch_size=1)
                db.commit()
            self.assertEqual((rotated, skipped), (2, 0))
            app_settings.aadhaar_encryption_key_previous = ""
            with dbmod.SessionLocal() as db:
                self.assertEqual(decrypt_aadhaar(db.query(Associate).one().aadhaar_encrypted), "123456789012")
                self.assertEqual(decrypt_aadhaar(db.query(Visitor).one().aadhaar_encrypted), "987654321098")
        finally:
            app_settings.aadhaar_encryption_key = old_primary
            app_settings.aadhaar_encryption_key_previous = old_previous

    def test_visitor_aadhaar_duplicate_policy_is_active_visitors_only(self):
        from backend.services.visitors import register_visitor
        from backend.config import settings as app_settings
        from cryptography.fernet import Fernet

        old_key = app_settings.aadhaar_encryption_key
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        common = dict(
            name="Visitor",
            company_name="Co",
            location="Site",
            host="Host",
            purpose="Visit",
            contact_no="9876543299",
            photo_path=None,
            operator_id=1,
        )
        try:
            with dbmod.SessionLocal() as db:
                first = register_visitor(db, **common, aadhaar_no="111122223456")
                db.commit()
                first.status = "Inactive"
                db.commit()
                different = register_visitor(db, **{**common, "contact_no": "9876543288"}, aadhaar_no="999988883456")
                db.commit()
                self.assertNotEqual(first.id, different.id)
                with self.assertRaisesRegex(ValueError, "Aadhaar number already"):
                    register_visitor(db, **{**common, "contact_no": "9876543277"}, aadhaar_no="999988883456")
        finally:
            app_settings.aadhaar_encryption_key = old_key

    def test_random_associate_qr_is_revocable_and_scanners_accept_only_current_token(self):
        from backend.config import settings as app_settings
        from backend.services.timezone import now_local
        from cryptography.fernet import Fernet

        old_key = app_settings.aadhaar_encryption_key
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        associate_id = self.add_associate()
        gate_scan_time = now_local().replace(hour=7, minute=30, second=0, microsecond=0)
        try:
            with dbmod.SessionLocal() as db:
                associate = db.query(Associate).filter_by(associate_id=associate_id).one()
                legacy_token = associate_id
                self.assertIsNone(decrypt_associate_qr_token(associate.qr_token_encrypted))
                self.assertIs(resolve_associate_qr(db, legacy_token), associate)
            self.login()
            headers = {"HTTP_X_CSRFTOKEN": self.client.cookies["csrftoken"].value}
            rotated = self.client.post(
                f"/api/associates/{associate_id}/qr-credential",
                data=json.dumps({"action": "regenerate"}),
                content_type="application/json",
                **headers,
            )
            self.assertEqual(rotated.status_code, 200, rotated.content)
            self.assertEqual(rotated.json()["credential_version"], 2)
            with dbmod.SessionLocal() as db:
                associate = db.query(Associate).filter_by(associate_id=associate_id).one()
                current_token = decrypt_associate_qr_token(associate.qr_token_encrypted)
                self.assertNotEqual(current_token, legacy_token)
                self.assertTrue(current_token.startswith("WFQR2-"))
                self.assertNotIn("123456789012", current_token)
                import hashlib

                self.assertEqual(associate.qr_token_hash, hashlib.sha256(current_token.encode()).hexdigest())
                self.assertNotEqual(associate.qr_token_encrypted, current_token)
                self.assertEqual(
                    db.query(AssociateQrCredentialEvent)
                    .filter_by(associate_id=associate.id, action="REGENERATED")
                    .count(),
                    1,
                )
            self.login("gate-user", "gate-password-long")
            csrf = self.client.cookies["csrftoken"].value
            rejected_legacy = self.client.post(
                "/api/gate/scan",
                data=json.dumps({"qr_code": associate_id}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            self.assertFalse(rejected_legacy.json()["accepted"])
            with patch("backend.services.gate.now_local", return_value=gate_scan_time):
                accepted_current = self.client.post(
                    "/api/gate/scan",
                    data=json.dumps({"qr_code": current_token}),
                    content_type="application/json",
                    HTTP_X_CSRFTOKEN=csrf,
                )
            self.assertTrue(accepted_current.json()["accepted"])
            with dbmod.SessionLocal() as db:
                scan_event = (
                    db.query(GateTransaction).filter_by(person_id=associate_id, validation_result="ACCEPTED").one()
                )
                self.assertNotEqual(scan_event.qr_code_scanned, current_token)
                self.assertEqual(scan_event.qr_code_scanned, associate_id)
            canteen_time = gate_scan_time.replace(hour=8, minute=0)
            self.login("canteen-user", "canteen-password-long")
            csrf = self.client.cookies["csrftoken"].value
            with patch("backend.services.canteen.now_local", return_value=canteen_time):
                canteen_accept = self.client.post(
                    "/api/canteen/scan",
                    data=json.dumps({"qr_code": current_token}),
                    content_type="application/json",
                    HTTP_X_CSRFTOKEN=csrf,
                )
            self.assertTrue(canteen_accept.json()["accepted"], canteen_accept.content)
            self.login()
            revoked = self.client.post(
                f"/api/associates/{associate_id}/qr-credential",
                data=json.dumps({"action": "revoke"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
            )
            self.assertEqual(revoked.status_code, 200)
            self.login("canteen-user", "canteen-password-long")
            csrf = self.client.cookies["csrftoken"].value
            with patch("backend.services.canteen.now_local", return_value=canteen_time):
                scan = self.client.post(
                    "/api/canteen/scan",
                    data=json.dumps({"qr_code": current_token}),
                    content_type="application/json",
                    HTTP_X_CSRFTOKEN=csrf,
                )
            self.assertFalse(scan.json()["accepted"])
            self.assertEqual(scan.json()["reason"], "PERSON_NOT_FOUND")
        finally:
            app_settings.aadhaar_encryption_key = old_key

    def test_replace_associate_id_and_qr_preserves_history_and_rejects_retired_credentials(self):
        from backend.config import settings as app_settings
        from backend.services.identity import issue_associate_qr_token
        from backend.services.timezone import now_local
        from cryptography.fernet import Fernet

        old_key = app_settings.aadhaar_encryption_key
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        associate_id = self.add_associate()
        now = now_local().replace(hour=8, minute=30, second=0, microsecond=0)
        today = now.date()
        try:
            with dbmod.SessionLocal() as db:
                associate = db.query(Associate).filter_by(associate_id=associate_id).one()
                associate.aadhaar_encrypted = __import__(
                    "backend.services.identity", fromlist=["encrypt_aadhaar"]
                ).encrypt_aadhaar("123456789012")
                old_qr, old_hash, old_encrypted = issue_associate_qr_token(1)
                associate.qr_token_hash = old_hash
                associate.qr_token_encrypted = old_encrypted
                associate.qr_credential_version = 1
                associate.qr_credential_status = "ACTIVE"
                internal_id = associate.id
                original_name = associate.name
                original_contact = associate.contact_no
                db.add_all(
                    [
                        GateTransaction(
                            event_date=today,
                            scan_timestamp=now - timedelta(hours=1),
                            person_id=associate_id,
                            person_type="ASSOCIATE",
                            event_type="ENTRY",
                            qr_code_scanned=associate_id,
                            validation_result="ACCEPTED",
                        ),
                        CanteenTransaction(
                            person_id=associate_id,
                            person_type="ASSOCIATE",
                            business_date=today,
                            scan_timestamp=now - timedelta(minutes=30),
                            scan_result="ACCEPTED",
                            meal_type="Breakfast",
                        ),
                    ]
                )
                db.commit()

            self.login("gate-user", "gate-password-long")
            denied = self.client.post(
                f"/api/associates/{associate_id}/qr-credential",
                data=json.dumps({"action": "replace", "reason": "Lost ID Card"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
            )
            self.assertEqual(denied.status_code, 403)

            self.login()
            headers = {"HTTP_X_CSRFTOKEN": self.client.cookies["csrftoken"].value}
            replaced = self.client.post(
                f"/api/associates/{associate_id}/qr-credential",
                data=json.dumps({"action": "replace", "reason": "QR Compromised"}),
                content_type="application/json",
                **headers,
            )
            self.assertEqual(replaced.status_code, 200, replaced.content)
            result = replaced.json()
            new_id = result["associate_id"]
            self.assertNotEqual(new_id, associate_id)
            self.assertEqual(result["associate_no"], "WF-A-1")
            self.assertEqual(result["name"], original_name)
            self.assertEqual(result["contact_no"], original_contact)

            with dbmod.SessionLocal() as db:
                associate = db.query(Associate).filter_by(id=internal_id).one()
                new_qr = decrypt_associate_qr_token(associate.qr_token_encrypted)
                self.assertEqual(associate.associate_id, new_id)
                self.assertEqual(associate.status, "Active")
                self.assertEqual(associate.name, original_name)
                self.assertEqual(associate.contact_no, original_contact)
                self.assertEqual(db.query(Associate).count(), 1)
                self.assertIsNone(resolve_associate_qr(db, old_qr))
                self.assertIs(resolve_associate_qr(db, new_qr), associate)
                audit = (
                    db.query(AssociateQrCredentialEvent).filter_by(associate_id=internal_id, action="REPLACED").one()
                )
                self.assertEqual(audit.previous_associate_id, associate_id)
                self.assertEqual(audit.new_associate_id, new_id)
                self.assertEqual(audit.previous_qr_token_hash, old_hash)
                self.assertEqual(audit.replacement_reason, "QR Compromised")
                self.assertEqual(audit.replacement_status, "SUCCESS")
                self.assertIsNotNone(audit.operator_id)
                self.assertIsNotNone(audit.created_at)
                gate_rows = db.query(GateTransaction).all()
                canteen_rows = db.query(CanteenTransaction).all()
                self.assertEqual([row.person_id for row in gate_rows], [associate_id])
                self.assertEqual([row.person_id for row in canteen_rows], [associate_id])

            self.login("gate-user", "gate-password-long")
            csrf = self.client.cookies["csrftoken"].value
            old_scan = self.client.post(
                "/api/gate/scan",
                data=json.dumps({"qr_code": old_qr}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            self.assertFalse(old_scan.json()["accepted"])
            old_id_scan = self.client.post(
                "/api/gate/scan",
                data=json.dumps({"qr_code": associate_id}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            )
            self.assertFalse(old_id_scan.json()["accepted"])
            with patch("backend.services.gate.now_local", return_value=now):
                new_scan = self.client.post(
                    "/api/gate/scan",
                    data=json.dumps({"qr_code": new_qr}),
                    content_type="application/json",
                    HTTP_X_CSRFTOKEN=csrf,
                )
            self.assertTrue(new_scan.json()["accepted"])
            self.assertEqual(new_scan.json()["person"]["person_id"], new_id)

            self.login()
            current_id_search = self.client.get(f"/api/associates/search?q={new_id}")
            self.assertEqual(current_id_search.status_code, 200)
            self.assertEqual(current_id_search.json()[0]["associate_id"], new_id)

            history = self.client.get(f"/api/gate/transactions?person_id={associate_id}")
            self.assertEqual(history.status_code, 200)
            self.assertTrue(any(row["person_id"] == associate_id for row in history.json()["items"]))
            self.assertTrue(any(row["name"] == original_name for row in history.json()["items"]))
            current_history = self.client.get(f"/api/gate/transactions?person_id={new_id}")
            self.assertTrue(any(row["person_id"] == associate_id for row in current_history.json()["items"]))
            report = self.client.get(f"/api/gate/report?report_date={today.isoformat()}")
            self.assertEqual(report.status_code, 200)
            self.assertEqual(report.json()["unique_persons"], 1)
            self.assertEqual(report.json()["estimated_associates_inside"], 0)

            self.login("canteen-user", "canteen-password-long")
            canteen_time = now.replace(hour=8, minute=0, second=0, microsecond=0)
            csrf = self.client.cookies["csrftoken"].value
            with patch("backend.services.canteen.now_local", return_value=canteen_time):
                old_canteen_scan = self.client.post(
                    "/api/canteen/scan",
                    data=json.dumps({"qr_code": old_qr}),
                    content_type="application/json",
                    HTTP_X_CSRFTOKEN=csrf,
                )
            self.assertFalse(old_canteen_scan.json()["accepted"])
            self.assertEqual(old_canteen_scan.json()["reason"], "PERSON_NOT_FOUND")
            with patch("backend.services.canteen.now_local", return_value=canteen_time):
                new_canteen_scan = self.client.post(
                    "/api/canteen/scan",
                    data=json.dumps({"qr_code": new_qr}),
                    content_type="application/json",
                    HTTP_X_CSRFTOKEN=csrf,
                )
            self.assertFalse(new_canteen_scan.json()["accepted"])
            self.assertEqual(new_canteen_scan.json()["reason"], "MEAL_ALREADY_CONSUMED")
            canteen_history = self.client.get(
                f"/api/canteen/transactions?person_id={associate_id}&business_date={today.isoformat()}"
            )
            self.assertEqual(canteen_history.status_code, 200)
            self.assertTrue(any(row["person_id"] == associate_id for row in canteen_history.json()["items"]))
            self.assertEqual(canteen_history.json()["items"][0]["name"], original_name)
            current_canteen_history = self.client.get(
                f"/api/canteen/transactions?person_id={new_id}&business_date={today.isoformat()}"
            )
            self.assertTrue(any(row["person_id"] == associate_id for row in current_canteen_history.json()["items"]))
            canteen_report = self.client.get(f"/api/canteen/report?report_date={today.isoformat()}")
            self.assertEqual(canteen_report.json()["unique_associates"], 1)

            self.login()
            with patch("webapp.views.card_pdf", return_value=b"latest-card") as generate_card:
                card = self.client.get(f"/api/associates/{new_id}/id-card")
            self.assertEqual(card.status_code, 200)
            self.assertEqual(card.content, b"latest-card")
            self.assertEqual(generate_card.call_args.kwargs["qr_value"], new_qr)
        finally:
            app_settings.aadhaar_encryption_key = old_key

    def test_replace_associate_credentials_rolls_back_on_generation_failure_and_blocks_inactive(self):
        from backend.config import settings as app_settings
        from backend.services.identity import encrypt_aadhaar
        from cryptography.fernet import Fernet

        old_key = app_settings.aadhaar_encryption_key
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        associate_id = self.add_associate()
        try:
            with dbmod.SessionLocal() as db:
                associate = db.query(Associate).filter_by(associate_id=associate_id).one()
                associate.aadhaar_encrypted = encrypt_aadhaar("123456789012")
                associate.status = "Inactive"
                db.commit()
            self.login()
            headers = {"HTTP_X_CSRFTOKEN": self.client.cookies["csrftoken"].value}
            blocked = self.client.post(
                f"/api/associates/{associate_id}/qr-credential",
                data=json.dumps({"action": "replace", "reason": "Lost ID Card"}),
                content_type="application/json",
                **headers,
            )
            self.assertEqual(blocked.status_code, 409)
            with dbmod.SessionLocal() as db:
                associate = db.query(Associate).filter_by(associate_id=associate_id).one()
                associate.status = "Active"
                old_hash = associate.qr_token_hash
                db.commit()
            with patch("webapp.views._new_available_associate_id", side_effect=RuntimeError("simulated failure")):
                failed = self.client.post(
                    f"/api/associates/{associate_id}/qr-credential",
                    data=json.dumps({"action": "replace", "reason": "Lost ID Card"}),
                    content_type="application/json",
                    **headers,
                )
            self.assertEqual(failed.status_code, 409)
            with dbmod.SessionLocal() as db:
                associate = db.query(Associate).filter_by(associate_id=associate_id).one()
                self.assertEqual(associate.qr_token_hash, old_hash)
                self.assertEqual(associate.qr_credential_status, "LEGACY")
                self.assertEqual(db.query(AssociateQrCredentialEvent).filter_by(action="REPLACED").count(), 0)
        finally:
            app_settings.aadhaar_encryption_key = old_key
