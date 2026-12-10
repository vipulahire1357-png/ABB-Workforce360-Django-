"""Attendance Overview: service rules, aggregation, permissions, filters and export.

Follows tests/test_django_web.py conventions: an isolated in-memory SQLite
engine is swapped into ``backend.db`` and Django's test client exercises the
real URL configuration.
"""

import csv
import io
import json
import os
import unittest
from datetime import date, datetime, time, timedelta
from unittest.mock import patch

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "workforce360.settings")
import django

django.setup()

from argon2 import PasswordHasher  # noqa: E402
from django.test import Client, SimpleTestCase, override_settings  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend import db as dbmod  # noqa: E402
from backend.models import Admin, Associate, AssociateQrCredentialEvent, Base, GateTransaction, Visitor  # noqa: E402
from backend.services import attendance as att  # noqa: E402
from backend.services.system_exit import SYSTEM_EXIT_QR_REFERENCE, system_exit_remark  # noqa: E402
from backend.services.timezone import business_date_for, site_tz  # noqa: E402

TODAY = date(2026, 3, 18)  # Wednesday; business date "today" for every test
WEEK = date(2026, 3, 9)  # Monday of a fully completed week (9–15 March 2026)


def moment(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), tzinfo=site_tz())


class AttendanceFixtures:
    """Small helpers shared by the service and HTTP tests."""

    _contact = 9876500000

    def add_associate(
        self,
        db,
        number,
        *,
        name=None,
        status="Active",
        joining=date(2025, 1, 1),
        contractor="Alpha Contractors",
        associate_id=None,
    ):
        AttendanceFixtures._contact += 1
        associate = Associate(
            associate_no=f"WF-A-{number}",
            associate_id=associate_id or f"WFQ-ATT-{number}",
            name=name or f"Associate {number}",
            contractor_name=contractor,
            joining_date=joining,
            contact_no=str(AttendanceFixtures._contact),
            emergency_contact="9000000000",
            aadhaar_last4="1234",
            photo_path="missing.jpg",
            status=status,
        )
        db.add(associate)
        db.flush()
        return associate

    def scan(
        self,
        db,
        person_id,
        when,
        *,
        event_type="ENTRY",
        result="ACCEPTED",
        person_type="ASSOCIATE",
        remark=None,
        qr=None,
    ):
        db.add(
            GateTransaction(
                event_date=business_date_for(when),
                scan_timestamp=when,
                person_id=person_id,
                person_type=person_type,
                event_type=event_type,
                qr_code_scanned=qr or person_id,
                validation_result=result,
                remark=remark,
            )
        )
        db.flush()


class AttendanceServiceTests(AttendanceFixtures, unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)
        self.db = self.Session()
        self.filters = att.validate_filters(status=None, view=None, sort=None, q=None)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def week(self, anchor=WEEK):
        return att.resolve_period("week", anchor.isoformat(), TODAY)

    def rows(self, period, **filters):
        merged = att.validate_filters(
            status=filters.pop("status", None),
            view=filters.pop("view", None),
            sort=filters.pop("sort", None),
            q=filters.pop("q", None),
        )
        return att.associate_attendance(self.db, period, TODAY, filters=merged, page_size=100, **filters)["items"]

    # 1 ----------------------------------------------------------------------
    def test_single_accepted_entry_marks_associate_present(self):
        a = self.add_associate(self.db, 1)
        self.scan(self.db, a.associate_id, moment(WEEK, 8))
        row = self.rows(self.week())[0]
        self.assertEqual(row["cells"][0]["status"], att.PRESENT)
        self.assertEqual(row["present_days"], 1)

    # 2 ----------------------------------------------------------------------
    def test_multiple_entries_on_same_business_date_count_once(self):
        a = self.add_associate(self.db, 1)
        for hour in (7, 9, 13, 18):
            self.scan(self.db, a.associate_id, moment(WEEK, hour))
        overview = att.build_overview(self.db, self.week(), TODAY)
        self.assertEqual(overview["trend"]["items"][0]["present"], 1)
        self.assertEqual(self.rows(self.week())[0]["present_days"], 1)

    # 3 ----------------------------------------------------------------------
    def test_no_entry_is_reported_as_no_entry_recorded_not_absent(self):
        self.add_associate(self.db, 1)
        row = self.rows(self.week())[0]
        self.assertEqual({c["status"] for c in row["cells"]}, {att.NO_ENTRY})
        self.assertEqual(row["no_entry_days"], 7)
        self.assertEqual(row["rate"], 0.0)

    # 4 + 5 ------------------------------------------------------------------
    def test_exit_manual_exit_system_exit_and_rejected_entries_never_create_attendance(self):
        a = self.add_associate(self.db, 1)
        self.scan(self.db, a.associate_id, moment(WEEK, 18), event_type="EXIT")
        self.scan(
            self.db, a.associate_id, moment(WEEK + timedelta(days=1), 23), event_type="EXIT", remark="Manual Exit"
        )
        self.scan(
            self.db,
            a.associate_id,
            moment(WEEK + timedelta(days=3), 3),
            event_type="EXIT",
            remark=system_exit_remark(),
            qr=SYSTEM_EXIT_QR_REFERENCE,
        )
        self.scan(self.db, a.associate_id, moment(WEEK + timedelta(days=4), 8), result="REJECTED")
        row = self.rows(self.week())[0]
        self.assertEqual(row["present_days"], 0)
        self.assertNotIn(att.PRESENT, {c["status"] for c in row["cells"]})

    # 6 ----------------------------------------------------------------------
    def test_business_day_boundary_at_0300_assigns_night_entries_to_previous_day(self):
        a = self.add_associate(self.db, 1)
        tuesday, wednesday = WEEK + timedelta(days=1), WEEK + timedelta(days=2)
        self.scan(self.db, a.associate_id, moment(wednesday, 1, 30))  # before 03:00 -> Tuesday
        b = self.add_associate(self.db, 2)
        self.scan(self.db, b.associate_id, moment(wednesday, 3, 0))  # at 03:00 -> Wednesday
        rows = {r["associate_no"]: r for r in self.rows(self.week())}
        self.assertEqual(rows["WF-A-1"]["cells"][1]["status"], att.PRESENT)
        self.assertEqual(rows["WF-A-1"]["cells"][2]["status"], att.NO_ENTRY)
        self.assertEqual(rows["WF-A-2"]["cells"][2]["status"], att.PRESENT)
        self.assertEqual(business_date_for(moment(wednesday, 1, 30)), tuesday)

    # 7 ----------------------------------------------------------------------
    def test_week_aggregation_returns_monday_to_sunday_with_counts(self):
        a = self.add_associate(self.db, 1)
        b = self.add_associate(self.db, 2)
        for offset in range(7):
            self.scan(self.db, a.associate_id, moment(WEEK + timedelta(days=offset), 8))
        self.scan(self.db, b.associate_id, moment(WEEK, 8))
        overview = att.build_overview(self.db, self.week(date(2026, 3, 12)), TODAY)
        items = overview["trend"]["items"]
        self.assertEqual([i["label"] for i in items], ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])
        self.assertEqual(items[0]["key"], "2026-03-09")
        self.assertEqual((items[0]["present"], items[0]["no_entry"], items[0]["rate"]), (2, 0, 100.0))
        self.assertEqual((items[1]["present"], items[1]["no_entry"], items[1]["rate"]), (1, 1, 50.0))
        self.assertEqual(overview["kpis"]["attendance_rate"]["value"], round(8 * 100 / 14, 1))

    # 8 ----------------------------------------------------------------------
    def test_month_aggregation_has_one_point_per_day_and_marks_today_and_future(self):
        a = self.add_associate(self.db, 1)
        self.scan(self.db, a.associate_id, moment(TODAY, 8))
        overview = att.build_overview(self.db, att.resolve_period("month", "2026-03-05", TODAY), TODAY)
        items = overview["trend"]["items"]
        self.assertEqual(len(items), 31)
        self.assertEqual(items[17]["state"], "in_progress")
        self.assertEqual(items[17]["present"], 1)
        self.assertTrue(all(i["state"] == "future" for i in items[18:]))
        self.assertEqual(overview["period"]["completed_days"], 17)
        self.assertEqual(overview["kpis"]["attendance_rate"]["expected_days"], 17)  # today excluded

    # 9 ----------------------------------------------------------------------
    def test_year_aggregation_has_twelve_monthly_points(self):
        a = self.add_associate(self.db, 1, joining=date(2025, 12, 1))
        for day in range(1, 32):
            self.scan(self.db, a.associate_id, moment(date(2026, 1, day), 8))
        overview = att.build_overview(self.db, att.resolve_period("year", "2026-06-01", TODAY), TODAY)
        items = overview["trend"]["items"]
        self.assertEqual([i["label"] for i in items][:3], ["Jan", "Feb", "Mar"])
        self.assertEqual(len(items), 12)
        self.assertEqual(overview["trend"]["value_basis"], "average_per_day")
        self.assertEqual((items[0]["rate"], items[0]["present"]), (100.0, 1))
        self.assertEqual(items[1]["rate"], 0.0)
        self.assertEqual(items[2]["state"], "in_progress")
        self.assertTrue(all(i["state"] == "future" for i in items[3:]))
        year_row = self.rows(att.resolve_period("year", "2026-01-01", TODAY))[0]
        self.assertEqual(year_row["cells"][0]["rate"], 100.0)
        self.assertEqual(year_row["cells"][3]["status"], att.FUTURE)

    # 10 ---------------------------------------------------------------------
    def test_previous_period_comparison_for_rate_and_total(self):
        a = self.add_associate(self.db, 1)
        self.add_associate(self.db, 2, joining=WEEK)  # joins this week -> roster grows 1 -> 2
        previous_monday = WEEK - timedelta(days=7)
        for offset in range(7):
            self.scan(self.db, a.associate_id, moment(previous_monday + timedelta(days=offset), 8))
        overview = att.build_overview(self.db, self.week(), TODAY)
        total = overview["kpis"]["total_associates"]
        rate = overview["kpis"]["attendance_rate"]
        self.assertEqual((total["value"], total["previous"], total["change_pct"]), (2, 1, 100.0))
        self.assertEqual((rate["value"], rate["previous"], rate["change_pp"]), (0.0, 100.0, -100.0))
        self.assertEqual(overview["period"]["comparison_label"], "vs last week")

    def test_current_period_comparison_uses_the_same_elapsed_days(self):
        first = self.add_associate(self.db, 1)
        second = self.add_associate(self.db, 2)
        current_start = TODAY - timedelta(days=TODAY.weekday())
        previous_start = current_start - timedelta(days=7)
        for offset in range(2):
            self.scan(self.db, first.associate_id, moment(previous_start + timedelta(days=offset), 8))
            self.scan(self.db, second.associate_id, moment(previous_start + timedelta(days=offset), 8))
            self.scan(self.db, first.associate_id, moment(current_start + timedelta(days=offset), 8))
        self.scan(self.db, second.associate_id, moment(current_start, 8))

        overview = att.build_overview(self.db, self.week(TODAY), TODAY)
        rate = overview["kpis"]["attendance_rate"]
        self.assertEqual((rate["value"], rate["previous"], rate["change_pp"]), (75.0, 100.0, -25.0))
        self.assertEqual(overview["period"]["comparison_label"], "vs same elapsed dates last week")

    def test_ambiguous_current_and_retired_id_is_not_attributed_to_either_associate(self):
        self.add_associate(self.db, 1, associate_id="WFQ-COLLIDING-ID")
        retired_owner = self.add_associate(self.db, 2)
        self.db.add(
            AssociateQrCredentialEvent(
                associate_id=retired_owner.id,
                action="REPLACED",
                credential_version=2,
                previous_associate_id="WFQ-COLLIDING-ID",
                new_associate_id=retired_owner.associate_id,
            )
        )
        self.scan(self.db, "WFQ-COLLIDING-ID", moment(WEEK, 8))

        rows = self.rows(self.week())
        self.assertEqual(len(rows), 2)
        self.assertEqual([row["present_days"] for row in rows], [0, 0])
        self.assertEqual({cell["status"] for row in rows for cell in row["cells"]}, {att.NO_ENTRY})

    # 11 ---------------------------------------------------------------------
    def test_attendance_percentage_uses_present_over_expected_days(self):
        a = self.add_associate(self.db, 1)
        for offset in range(5):
            self.scan(self.db, a.associate_id, moment(WEEK + timedelta(days=offset), 8))
        row = self.rows(self.week())[0]
        self.assertEqual((row["present_days"], row["expected_days"], row["no_entry_days"]), (5, 7, 2))
        self.assertEqual(row["rate"], 71.4)

    def test_days_before_joining_are_not_applicable(self):
        a = self.add_associate(self.db, 1, joining=WEEK + timedelta(days=3))
        self.scan(self.db, a.associate_id, moment(WEEK + timedelta(days=3), 8))
        row = self.rows(self.week())[0]
        self.assertEqual([c["status"] for c in row["cells"][:3]], [att.NOT_JOINED] * 3)
        self.assertEqual((row["expected_days"], row["rate"]), (4, 25.0))
        overview = att.build_overview(self.db, self.week(), TODAY)
        self.assertEqual(overview["trend"]["items"][0]["expected"], 0)

    def test_today_without_entry_is_pending_and_excluded_from_rates(self):
        self.add_associate(self.db, 1)
        row = self.rows(att.resolve_period("week", TODAY.isoformat(), TODAY))[0]
        statuses = [c["status"] for c in row["cells"]]
        self.assertEqual(statuses, [att.NO_ENTRY, att.NO_ENTRY, att.PENDING] + [att.FUTURE] * 4)
        self.assertEqual(row["expected_days"], 2)

    # 12 ---------------------------------------------------------------------
    def test_inactive_associates_excluded_from_kpis_and_listed_only_on_request(self):
        self.add_associate(self.db, 1)
        inactive = self.add_associate(self.db, 2, status="Inactive")
        self.scan(self.db, inactive.associate_id, moment(WEEK, 8))
        overview = att.build_overview(self.db, self.week(), TODAY)
        self.assertEqual(overview["kpis"]["total_associates"]["value"], 1)
        self.assertEqual(overview["trend"]["items"][0]["present"], 0)
        self.assertEqual([r["associate_no"] for r in self.rows(self.week())], ["WF-A-1"])
        row = self.rows(self.week(), status="inactive")[0]
        self.assertEqual((row["rate"], row["expected_days"]), (None, None))
        self.assertEqual(row["cells"][0]["status"], att.PRESENT)
        self.assertEqual(row["cells"][1]["status"], att.NOT_TRACKED)

    # 13 ---------------------------------------------------------------------
    def test_entries_under_retired_associate_id_count_for_the_same_associate(self):
        a = self.add_associate(self.db, 1, associate_id="WFQ-CURRENT-1")
        self.db.add(
            AssociateQrCredentialEvent(
                associate_id=a.id,
                action="REPLACED",
                credential_version=2,
                previous_associate_id="WFQ-RETIRED-1",
                new_associate_id="WFQ-CURRENT-1",
            )
        )
        self.scan(self.db, "WFQ-RETIRED-1", moment(WEEK, 8))
        self.scan(self.db, "WFQ-CURRENT-1", moment(WEEK, 15))  # same day, new ID -> still one day
        self.scan(self.db, "WFQ-CURRENT-1", moment(WEEK + timedelta(days=1), 8))
        self.scan(self.db, "WFQ-RETIRED-1", moment(WEEK + timedelta(days=2), 8))  # only the retired ID on Wed
        row = self.rows(self.week())[0]
        self.assertEqual(row["present_days"], 3)
        self.assertEqual(row["cells"][2]["status"], att.PRESENT)
        overview = att.build_overview(self.db, self.week(), TODAY)
        self.assertEqual([i["present"] for i in overview["trend"]["items"][:3]], [1, 1, 1])
        self.assertEqual(self.rows(self.week(), q="RETIRED-1")[0]["associate_id"], "WFQ-CURRENT-1")

    def test_visitors_excluded_and_legacy_worker_rows_included(self):
        a = self.add_associate(self.db, 1)
        self.scan(self.db, a.associate_id, moment(WEEK, 8), person_type="WORKER")
        self.db.add(
            Visitor(
                visitor_no="WF-V-1",
                visitor_id=a.associate_id,
                name="Visitor",
                company_name="X",
                location="X",
                host="H",
                purpose="P",
                contact_no="9111111111",
                aadhaar_last4="1111",
                registration_timestamp=moment(WEEK, 7),
                expiration_timestamp=moment(WEEK, 23),
            )
        )
        self.scan(self.db, a.associate_id, moment(WEEK + timedelta(days=1), 8), person_type="VISITOR")
        row = self.rows(self.week())[0]
        self.assertEqual([c["status"] for c in row["cells"][:2]], [att.PRESENT, att.NO_ENTRY])

    # 15 ---------------------------------------------------------------------
    def test_search_contractor_and_attendance_filters(self):
        a = self.add_associate(self.db, 1, name="Rahul Sharma", contractor="Alpha")
        b = self.add_associate(self.db, 2, name="Priya Patel", contractor="Beta")
        for offset in range(7):
            self.scan(self.db, a.associate_id, moment(WEEK + timedelta(days=offset), 8))
        self.scan(self.db, b.associate_id, moment(WEEK, 8))
        period = self.week()
        self.assertEqual([r["name"] for r in self.rows(period, q="priya")], ["Priya Patel"])
        self.assertEqual([r["name"] for r in self.rows(period, q="WF-A-1")], ["Rahul Sharma"])
        self.assertEqual([r["name"] for r in self.rows(period, q="%")], [])  # LIKE wildcards are escaped
        self.assertEqual([r["name"] for r in self.rows(period, contractor="Beta")], ["Priya Patel"])
        self.assertEqual([r["name"] for r in self.rows(period, view="perfect")], ["Rahul Sharma"])
        self.assertEqual([r["name"] for r in self.rows(period, view="below_target")], ["Priya Patel"])
        self.assertEqual([r["name"] for r in self.rows(period, sort="rate_asc")], ["Priya Patel", "Rahul Sharma"])
        paged = att.associate_attendance(self.db, period, TODAY, filters=self.filters, page=2, page_size=1)
        self.assertEqual(
            (paged["total"], paged["items"][0]["serial"], paged["items"][0]["name"]), (2, 2, "Rahul Sharma")
        )

    def test_invalid_parameters_are_rejected(self):
        for kind, anchor in (("day", ""), ("week", "2026-13-01"), ("week", "1999-12-31"), ("month", "x")):
            with self.subTest(kind=kind, anchor=anchor), self.assertRaises(att.AttendanceParameterError):
                att.resolve_period(kind, anchor, TODAY)
        for bad in ({"status": "gone"}, {"view": "x"}, {"sort": "random"}):
            with self.subTest(bad=bad), self.assertRaises(att.AttendanceParameterError):
                att.validate_filters(status=bad.get("status"), view=bad.get("view"), sort=bad.get("sort"), q=None)
        self.assertEqual(att.resolve_period(None, None, TODAY).start, date(2026, 3, 16))

    # 16 ---------------------------------------------------------------------
    def test_export_contains_rows_codes_and_neutralises_formulas(self):
        a = self.add_associate(self.db, 1, name='=HYPERLINK("http://x")')
        self.scan(self.db, a.associate_id, moment(WEEK, 8))
        filename, rows = att.export_rows(self.db, self.week(), TODAY, filters=self.filters, kind="table")
        self.assertEqual(filename, "attendance-table-week-2026-03-09-2026-03-15.csv")
        self.assertEqual(rows[0][:6], ["#", "Associate No.", "Associate ID", "Name", "Contractor", "Status"])
        self.assertEqual(rows[1][3], '\'=HYPERLINK("http://x")')
        self.assertEqual(rows[1][6:13], ["P", "NE", "NE", "NE", "NE", "NE", "NE"])
        self.assertEqual(rows[1][-1], 14.3)
        _, report = att.export_rows(self.db, self.week(), TODAY, filters=self.filters, kind="report")
        self.assertEqual(report[0], ["Workforce360 Attendance Report"])
        flat = " ".join(str(v) for line in report for v in line)
        self.assertNotIn("9876", flat)  # no contact numbers
        self.assertNotIn("1234", flat)  # no Aadhaar digits

    def test_aggregation_never_loads_gate_transaction_objects(self):
        a = self.add_associate(self.db, 1)
        for offset in range(40):
            self.scan(self.db, a.associate_id, moment(WEEK - timedelta(days=offset), 8))
        self.db.commit()
        loaded = []
        listener = lambda instance, _ctx: loaded.append(instance)  # noqa: E731
        event.listen(GateTransaction, "load", listener)
        try:
            for kind in att.PERIODS:
                period = att.resolve_period(kind, WEEK.isoformat(), TODAY)
                att.build_overview(self.db, period, TODAY)
                att.associate_attendance(self.db, period, TODAY, filters=self.filters)
                att.export_rows(self.db, period, TODAY, filters=self.filters, kind="report")
        finally:
            event.remove(GateTransaction, "load", listener)
        self.assertEqual(loaded, [])


@override_settings(
    SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies",
    ALLOWED_HOSTS=["testserver", "127.0.0.1", "localhost"],
)
class AttendanceHttpTests(AttendanceFixtures, SimpleTestCase):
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
        self.today_patch = patch("webapp.attendance_views.business_today", return_value=TODAY)
        self.today_patch.start()
        self.addCleanup(self.today_patch.stop)
        with dbmod.SessionLocal() as db:
            for model in (Admin, AssociateQrCredentialEvent, GateTransaction, Visitor, Associate):
                db.query(model).delete()
            hasher = PasswordHasher()
            db.add_all(
                [
                    Admin(username="att-admin", password_hash=hasher.hash("att-admin-password"), role="ADMIN"),
                    Admin(username="att-gate", password_hash=hasher.hash("att-gate-password"), role="GATE"),
                    Admin(username="att-canteen", password_hash=hasher.hash("att-canteen-password"), role="CANTEEN"),
                ]
            )
            a = self.add_associate(db, 1, name="Rahul Sharma")
            self.add_associate(db, 2, name="Priya Patel", contractor="Beta")
            self.scan(db, a.associate_id, moment(WEEK, 8))
            db.commit()

    def login(self, username, password):
        self.client.get("/")
        token = self.client.cookies["csrftoken"].value
        response = self.client.post(
            "/api/auth/login",
            data=json.dumps({"username": username, "password": password}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(response.status_code, 200)

    # 14 ---------------------------------------------------------------------
    def test_attendance_endpoints_require_admin(self):
        urls = ("/api/attendance/overview", "/api/attendance/associates", "/api/attendance/export")
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 401, url)
        for username, password in (("att-gate", "att-gate-password"), ("att-canteen", "att-canteen-password")):
            self.login(username, password)
            for url in urls:
                self.assertEqual(self.client.get(url).status_code, 403, f"{username} {url}")
        self.login("att-admin", "att-admin-password")
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertEqual(
            self.client.post(
                "/api/attendance/overview", HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value
            ).status_code,
            405,
        )

    def test_overview_and_associates_payloads(self):
        self.login("att-admin", "att-admin-password")
        overview = self.client.get(f"/api/attendance/overview?period=week&date={WEEK.isoformat()}").json()
        self.assertEqual(overview["period"]["start"], "2026-03-09")
        self.assertEqual(overview["kpis"]["total_associates"]["value"], 2)
        self.assertEqual(overview["kpis"]["attendance_rate"]["value"], round(100 / 14, 1))
        self.assertEqual(overview["contractors"], ["Alpha Contractors", "Beta"])
        self.assertIn("generated_at", overview)
        listing = self.client.get(f"/api/attendance/associates?period=week&date={WEEK.isoformat()}&q=rahul").json()
        self.assertEqual(listing["total"], 1)
        item = listing["items"][0]
        self.assertEqual(item["cells"][0]["status"], "present")
        for private in ("contact_no", "emergency_contact", "aadhaar_last4", "aadhaar_masked"):
            self.assertNotIn(private, item)

    def test_parameter_validation_returns_422(self):
        self.login("att-admin", "att-admin-password")
        for query in (
            "period=decade",
            "date=2026-02-30",
            "date=20260203",
            "date=1990-01-01",
            "status=deleted",
            "page=abc",
            "page=0",
            "page_size=101",
            "view=everyone",
        ):
            self.assertEqual(self.client.get(f"/api/attendance/associates?{query}").status_code, 422, query)
        self.assertEqual(self.client.get("/api/attendance/export?kind=pdf").status_code, 422)

    def test_export_returns_csv_attachment(self):
        self.login("att-admin", "att-admin-password")
        response = self.client.get(f"/api/attendance/export?period=week&date={WEEK.isoformat()}&kind=table")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn('filename="attendance-table-week-2026-03-09-2026-03-15.csv"', response["Content-Disposition"])
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("no-store", response["Cache-Control"])
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(rows[0][0], "#")
        self.assertEqual({r[3] for r in rows[1:]}, {"Rahul Sharma", "Priya Patel"})

    def test_attendance_json_responses_are_not_cached(self):
        self.login("att-admin", "att-admin-password")
        response = self.client.get(f"/api/attendance/overview?period=week&date={WEEK.isoformat()}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])

    def test_sidebar_shows_attendance_under_associate_management_for_admin_only(self):
        self.login("att-admin", "att-admin-password")
        page = self.client.get("/")
        self.assertContains(page, 'data-nav-group="associate-management"')
        self.assertContains(page, 'class="navitem nav-subitem" data-page="attendance"')
        self.assertContains(page, 'id="page-attendance"')
        self.assertContains(page, 'data-page="associates"')
        self.login("att-gate", "att-gate-password")
        page = self.client.get("/")
        self.assertNotContains(page, 'data-page="attendance"')
        self.assertNotContains(page, 'id="page-attendance"')


if __name__ == "__main__":
    unittest.main()
