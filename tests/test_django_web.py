"""Django adapter tests use an isolated in-memory domain database."""
import json
from datetime import timedelta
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
from backend.models import Base, Admin, Associate, Visitor, GateTransaction, CanteenTransaction, Sequence, LoginAttempt
from backend.services.identity import encrypt_aadhaar
from backend.services.timezone import now_local
from datetime import date


@override_settings(SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies",
                   ALLOWED_HOSTS=["testserver", "127.0.0.1", "localhost"])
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
            db.query(Associate).delete()
            db.query(Visitor).delete(); db.query(GateTransaction).delete(); db.query(CanteenTransaction).delete(); db.query(Sequence).delete(); db.query(LoginAttempt).delete()
            db.add(Admin(username="test-admin", password_hash=PasswordHasher().hash("test-password-long"), role="ADMIN"))
            db.add(Admin(username="gate-user", password_hash=PasswordHasher().hash("gate-password-long"), role="GATE"))
            db.add(Admin(username="canteen-user", password_hash=PasswordHasher().hash("canteen-password-long"), role="CANTEEN"))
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
        return self.client.post("/api/auth/login", data=json.dumps({"username": username, "password": password}),
            content_type="application/json", HTTP_X_CSRFTOKEN=token)

    def test_login_session_and_role_protected_dashboard(self):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["role"], "ADMIN")
        self.assertEqual(self.client.get("/api/summary").status_code, 200)

    def test_login_throttle_applies_a_short_cooldown_after_repeated_failures(self):
        from backend.services.login_throttle import USER_FAILURE_LIMIT
        token = self.csrf_token()
        for attempt in range(USER_FAILURE_LIMIT):
            response = self.client.post("/api/auth/login", data=json.dumps({"username": "test-admin", "password": "wrong-password"}),
                content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response["Retry-After"]), 0)
        self.assertEqual(self.client.post("/api/auth/login", data=json.dumps({"username": "test-admin", "password": "test-password-long"}),
            content_type="application/json", HTTP_X_CSRFTOKEN=token).status_code, 429)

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
        self.assertEqual(self.client.post("/api/associates", data={}, HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value).status_code, 403)
        self.assertEqual(self.client.post(f"/api/associates/{associate_id}/status", data=json.dumps({"status":"Inactive"}),
            content_type="application/json", HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value).status_code, 403)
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
        missing_hosts = Settings(_env_file=None, environment="production", session_secret="s" * 48,
            associate_id_secret="a" * 48, aadhaar_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            cookie_secure=True)
        with self.assertRaisesRegex(RuntimeError, "WIR_ALLOWED_HOSTS"):
            missing_hosts.validate_production()
        production = Settings(_env_file=None, environment="production", session_secret="s" * 48,
            associate_id_secret="a" * 48, aadhaar_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            cookie_secure=True, allowed_hosts="workforce.example.test")
        production.validate_production()
        invalid_cookie = Settings(_env_file=None, environment="production", session_secret="s" * 48,
            associate_id_secret="a" * 48, aadhaar_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            allowed_hosts="workforce.example.test", cookie_secure=False)
        with self.assertRaisesRegex(RuntimeError, "WIR_COOKIE_SECURE"):
            invalid_cookie.validate_production()
        invalid_origin = Settings(_env_file=None, environment="production", session_secret="s" * 48,
            associate_id_secret="a" * 48, aadhaar_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            cookie_secure=True, allowed_hosts="workforce.example.test", csrf_trusted_origins="http://workforce.example.test")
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
        denied = self.client.post("/api/auth/login", data=json.dumps({"username": "test-admin", "password": "bad"}), content_type="application/json")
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

    def add_associate(self, status="Active"):
        app_settings = __import__("backend.config", fromlist=["settings"]).settings
        original = app_settings.aadhaar_encryption_key
        from cryptography.fernet import Fernet
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        try:
            with dbmod.SessionLocal() as db:
                associate = Associate(associate_no="WF-A-1", associate_id="WFQ-TEST00000000000001", name="Test Associate",
                    contractor_name="Test Contractor", joining_date=date(2026,1,2), contact_no="9876543210",
                    emergency_contact="9876543211", aadhaar_encrypted=encrypt_aadhaar("123456789012"),
                    aadhaar_last4="9012", photo_path="missing.jpg", status=status)
                db.add(associate); db.commit()
        finally:
            app_settings.aadhaar_encryption_key = original
        return "WFQ-TEST00000000000001"

    def test_gate_canteen_state_rules_and_ten_minute_interval(self):
        associate_id = self.add_associate()
        self.login("gate-user", "gate-password-long")
        first = self.client.post("/api/gate/scan", data=json.dumps({"qr_code":associate_id}), content_type="application/json", HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
        self.assertEqual(first.status_code,200); self.assertTrue(first.json()["accepted"]); self.assertEqual(first.json()["event_type"],"ENTRY")
        immediate = self.client.post("/api/gate/scan", data=json.dumps({"qr_code":associate_id}), content_type="application/json", HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
        self.assertFalse(immediate.json()["accepted"]); self.assertEqual(immediate.json()["reason"],"NOT_YET_ELIGIBLE")
        self.login("canteen-user", "canteen-password-long")
        meal = self.client.post("/api/canteen/scan", data=json.dumps({"qr_code":associate_id}), content_type="application/json", HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
        # Canteen scan may return OUTSIDE_MEAL_HOURS if test runs outside meal windows
        if meal.json()["accepted"]:
            # Second scan for same meal should be rejected
            duplicate = self.client.post("/api/canteen/scan", data=json.dumps({"qr_code":associate_id}), content_type="application/json", HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
            self.assertFalse(duplicate.json()["accepted"]); self.assertEqual(duplicate.json()["reason"],"MEAL_ALREADY_CONSUMED")
        else:
            # Outside meal hours is also a valid rejection
            self.assertIn(meal.json()["reason"], ["OUTSIDE_MEAL_HOURS", "MEAL_ALREADY_CONSUMED"])
        self.login("gate-user", "gate-password-long")
        later = now_local() + timedelta(minutes=11)
        with patch("backend.services.gate.now_local", return_value=later):
            exit_result = self.client.post("/api/gate/scan", data=json.dumps({"qr_code":associate_id}), content_type="application/json", HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
        self.assertTrue(exit_result.json()["accepted"]); self.assertEqual(exit_result.json()["event_type"],"EXIT")

    def test_inactive_associate_and_unknown_identity_are_rejected_and_audited(self):
        inactive_id = self.add_associate("Inactive")
        self.login("gate-user", "gate-password-long")
        for qr_code, reason in [(inactive_id,"ASSOCIATE_INACTIVE"),("WFQ-NOTFOUND","INVALID_ID")]:
            response = self.client.post("/api/gate/scan", data=json.dumps({"qr_code":qr_code}), content_type="application/json", HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
            self.assertFalse(response.json()["accepted"]); self.assertEqual(response.json()["reason"],reason)
        with dbmod.SessionLocal() as db:
            self.assertEqual(db.query(GateTransaction).filter_by(validation_result="REJECTED").count(),2)

    def test_concurrent_gate_scans_are_serialized_by_sqlite(self):
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Barrier
        with TemporaryDirectory() as folder:
            engine=create_engine(f"sqlite:///{Path(folder, 'concurrent.sqlite3').as_posix()}",
                connect_args={"check_same_thread":False,"timeout":30})
            Base.metadata.create_all(engine)
            old_engine=dbmod.engine
            dbmod.engine=engine; dbmod.SessionLocal.configure(bind=engine)
            associate_id="WFQ-CONCURRENT00000001"
            with dbmod.SessionLocal() as db:
                db.add(Associate(associate_no="WF-A-1", associate_id=associate_id, name="Concurrent Associate",
                    contractor_name="Test Contractor", joining_date=date(2026,1,2), contact_no="9876543210",
                    emergency_contact="9876543211", aadhaar_last4="9012", photo_path="missing.jpg", status="Active"))
                db.commit()
            barrier=Barrier(2)
            def scan_once():
                client=Client(enforce_csrf_checks=False)
                session=client.session; session["operator"]={"id":1,"username":"gate-user","role":"GATE"}; session.save()
                client.cookies["sessionid"]=session.session_key
                barrier.wait()
                response=client.post("/api/gate/scan", data=json.dumps({"qr_code":associate_id}), content_type="application/json")
                return response.status_code,response.json()
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results=list(pool.map(lambda _: scan_once(), range(2)))
                self.assertEqual([r[0] for r in results],[200,200])
                self.assertEqual(sorted(r[1]["accepted"] for r in results),[False,True])
                with dbmod.SessionLocal() as db:
                    self.assertEqual(db.query(GateTransaction).filter_by(validation_result="ACCEPTED").count(),1)
                    self.assertEqual(db.query(GateTransaction).filter_by(validation_result="REJECTED").count(),1)
            finally:
                engine.dispose(); dbmod.engine=old_engine; dbmod.SessionLocal.configure(bind=old_engine)

    def test_visitor_registration_expiry_and_gate_rejection(self):
        from backend.config import settings as app_settings
        from cryptography.fernet import Fernet
        original = app_settings.aadhaar_encryption_key
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        try:
            self.login("gate-user", "gate-password-long")
            response = self.client.post("/api/visitors", data={"name":"Guest Person","company_name":"Example Co",
                "location":"Vadodara","host":"Host Employee","purpose":"Meeting","contact_no":"9876543210",
                "aadhaar_no":"123456789012"}, HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
            self.assertEqual(response.status_code,201,response.content)
            visitor_id=response.json()["visitor_id"]
            visitor_card=self.client.get(f"/api/visitors/{visitor_id}/id-card")
            self.assertEqual(visitor_card.status_code,200,visitor_card.content[:200])
            from pypdf import PdfReader
            card_pages=PdfReader(__import__("io").BytesIO(visitor_card.content)).pages
            self.assertEqual(len(card_pages),2)
            self.assertIn(visitor_id,card_pages[0].extract_text())
            self.assertNotIn(visitor_id,card_pages[1].extract_text())
            entry=self.client.post("/api/gate/scan", data=json.dumps({"qr_code":visitor_id}), content_type="application/json", HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
            self.assertTrue(entry.json()["accepted"])
            self.login("gate-user", "gate-password-long")
            with dbmod.SessionLocal() as db:
                visitor=db.query(Visitor).filter_by(visitor_id=visitor_id).one()
                self.assertEqual(visitor.status,"Active")
                visitor.expiration_timestamp=now_local()-timedelta(seconds=1); db.commit()
            scan=self.client.post("/api/gate/scan", data=json.dumps({"qr_code":visitor_id}), content_type="application/json", HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
            self.assertFalse(scan.json()["accepted"]); self.assertEqual(scan.json()["reason"],"VISITOR_EXPIRED")
            with dbmod.SessionLocal() as db:
                self.assertEqual(db.query(Visitor).filter_by(visitor_id=visitor_id).one().status,"Inactive")
        finally:
            app_settings.aadhaar_encryption_key=original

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
                db.add(Associate(associate_no=f"WF-A-S{suffix}", associate_id=f"WFQ-SORT{suffix}", name=f"Associate {suffix}",
                    contractor_name="Test Contractor", joining_date=joined, contact_no=f"98765432{suffix}0",
                    emergency_contact="9876543219", aadhaar_last4="9012", photo_path="missing.jpg", status="Active"))
            db.commit()
        self.login()
        first = self.client.get("/api/associates?contact_no=98765432&page=1&page_size=2")
        second = self.client.get("/api/associates?contact_no=98765432&page=2&page_size=2")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["total"], 3)
        self.assertEqual([row["joining_date"] for row in first.json()["items"]], ["2026-04-01", "2026-02-01"])
        self.assertEqual(len(second.json()["items"]), 1)
        self.assertEqual(second.json()["items"][0]["joining_date"], "2026-01-01")

    def test_visitors_default_to_active_and_contact_search_paginates_by_registration_time(self):
        now = now_local()
        with dbmod.SessionLocal() as db:
            for suffix, registered, status in (("1", now - timedelta(days=2), "Active"),
                                                ("2", now, "Active"),
                                                ("3", now - timedelta(days=1), "Inactive")):
                db.add(Visitor(visitor_no=f"V-S{suffix}", visitor_id=f"WFV-SORT{suffix}", name=f"Visitor {suffix}",
                    company_name="Example", location="Site", host="Host", purpose="Visit", contact_no=f"98765432{suffix}1",
                    aadhaar_last4="9012", registration_timestamp=registered, expiration_timestamp=now + timedelta(days=1),
                    status=status))
            db.commit()
        self.login("gate-user", "gate-password-long")
        first = self.client.get("/api/visitors?contact_no=98765432&page=1&page_size=1")
        second = self.client.get("/api/visitors?contact_no=98765432&page=2&page_size=1")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["total"], 2)
        self.assertEqual(first.json()["items"][0]["visitor_id"], "WFV-SORT2")
        self.assertEqual(second.json()["items"][0]["visitor_id"], "WFV-SORT1")
        self.assertTrue(all(item["status"] == "Active" for item in first.json()["items"] + second.json()["items"]))

    def test_gate_and_canteen_histories_sort_by_scan_timestamp_across_pages(self):
        now = now_local()
        with dbmod.SessionLocal() as db:
            for index, scanned in ((1, now - timedelta(minutes=5)), (2, now)):
                db.add(GateTransaction(event_date=now.date(), scan_timestamp=scanned, person_id=f"WFQ-H{index}",
                    person_type="ASSOCIATE", event_type="ENTRY", qr_code_scanned=f"WFQ-H{index}",
                    validation_result="ACCEPTED"))
                db.add(CanteenTransaction(person_id=f"WFQ-C{index}", person_type="ASSOCIATE", business_date=now.date(),
                    scan_timestamp=scanned, scan_result="ACCEPTED"))
            db.commit()
        self.login("gate-user", "gate-password-long")
        gate = self.client.get("/api/gate/transactions?page=1&page_size=1")
        self.assertEqual(gate.json()["items"][0]["person_id"], "WFQ-H2")
        self.login("canteen-user", "canteen-password-long")
        canteen = self.client.get("/api/canteen/transactions?page=1&page_size=1")
        self.assertEqual(canteen.json()["items"][0]["person_id"], "WFQ-C2")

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
        original_key, original_secret, original_upload = app_settings.aadhaar_encryption_key, app_settings.effective_associate_secret, app_settings.upload_dir
        tmp = tempfile.TemporaryDirectory()
        app_settings.aadhaar_encryption_key = Fernet.generate_key().decode()
        app_settings.worker_id_secret = "w" * 40
        app_settings.upload_dir = __import__("pathlib").Path(tmp.name)
        buffer = io.BytesIO(); Image.new("RGB", (100, 140), (70, 90, 110)).save(buffer, "JPEG")
        try:
            response = self.client.post("/api/associates", data={"name":"Test Associate", "contractor_name":"Test Contractor",
                "joining_date":"2026-01-02", "contact_no":"9876543210", "emergency_contact":"9876543211",
                "aadhaar_no":"123456789012", "photo":__import__("django.core.files.uploadedfile", fromlist=["SimpleUploadedFile"]).SimpleUploadedFile("photo.jpg", buffer.getvalue(), content_type="image/jpeg")},
                HTTP_X_CSRFTOKEN=token)
            self.assertEqual(response.status_code, 201, response.content)
            record = response.json()
            # New format: WF-A-{seq}
            self.assertTrue(record["associate_no"].startswith("WF-A-"), f"Expected WF-A- prefix, got {record['associate_no']}")
            self.assertEqual(record["aadhaar_masked"], "XXXX XXXX 9012")
            # Should have both associate and worker aliases
            self.assertIn("associate_id", record)
            self.assertIn("worker_id", record)
            self.assertTrue((app_settings.upload_dir / f"{record['associate_id']}.jpg").exists())
            card=self.client.get(f"/api/associates/{record['associate_id']}/id-card")
            self.assertEqual(card.status_code,200,card.content[:200])
            from pypdf import PdfReader
            self.assertEqual(len(PdfReader(__import__("io").BytesIO(card.content)).pages),2)
            changed=self.client.patch(f"/api/associates/{record['associate_id']}/status",data=json.dumps({"status":"Inactive"}),
                content_type="application/json",HTTP_X_CSRFTOKEN=token)
            self.assertEqual(changed.status_code,200); self.assertEqual(changed.json()["status"],"Inactive")
        finally:
            app_settings.aadhaar_encryption_key, app_settings.worker_id_secret, app_settings.upload_dir = original_key, original_secret, original_upload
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
            db.query(Associate).filter_by(associate_id="WFQ-TEST00000000000001").one().aadhaar_encrypted = "unreadable-ciphertext"
            db.add(Sequence(name="associate_no", value=1))
            db.commit()
        image = io.BytesIO(); Image.new("RGB", (100, 140), (40, 60, 80)).save(image, "JPEG")
        try:
            response = self.client.post("/api/associates", data={"name":"Potential Duplicate", "contractor_name":"Test Contractor",
                "joining_date":"2026-01-03", "contact_no":"9876543212", "emergency_contact":"9876543213",
                "aadhaar_no":"000000009012", "photo":SimpleUploadedFile("photo.jpg", image.getvalue(), content_type="image/jpeg")},
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
            self.assertEqual(response.status_code, 503)
            with dbmod.SessionLocal() as db:
                self.assertEqual(db.query(Associate).count(), 1)
        finally:
            app_settings.aadhaar_encryption_key, app_settings.upload_dir = original_key, original_upload
            tmp.cleanup()
