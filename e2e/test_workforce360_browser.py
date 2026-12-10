"""Small Playwright smoke journey against an isolated Workforce 360 database."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from playwright.sync_api import sync_playwright
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def browser_server(tmp_path_factory):
    root = tmp_path_factory.mktemp("workforce360-browser")
    db_file = root / "browser.sqlite3"
    env = os.environ.copy()
    env.update(
        {
            "WIR_ENVIRONMENT": "development",
            "WIR_DEBUG": "true",
            "WIR_DATABASE_URL": f"sqlite:///{db_file.as_posix()}",
            "WIR_SESSION_SECRET": "browser-test-session-secret-123456789012",
            "WIR_ASSOCIATE_ID_SECRET": "browser-test-associate-id-secret-123456",
            "WIR_UPLOAD_DIR": str(root / "uploads" / "associates"),
            "WIR_VISITOR_UPLOAD_DIR": str(root / "uploads" / "visitors"),
            "WIR_COOKIE_SECURE": "false",
        }
    )
    subprocess.run([sys.executable, "-m", "backend.migrations.cli", "upgrade"], cwd=ROOT, env=env, check=True)
    from backend.models import Admin, Associate, Visitor
    from backend.services.timezone import now_local

    engine = create_engine(env["WIR_DATABASE_URL"])
    now = now_local()
    with Session(engine) as db:
        db.add_all(
            [
                Admin(
                    username="browser-admin",
                    password_hash=PasswordHasher().hash("Browser-Only-Password-123!"),
                    role="ADMIN",
                ),
                Admin(
                    username="browser-gate",
                    password_hash=PasswordHasher().hash("Browser-Only-Password-123!"),
                    role="GATE",
                ),
                Admin(
                    username="browser-canteen",
                    password_hash=PasswordHasher().hash("Browser-Only-Password-123!"),
                    role="CANTEEN",
                ),
                Associate(
                    associate_no="WF-A-9001",
                    associate_id="E2E-ASSOCIATE-ACTIVE",
                    name="Browser Newest",
                    contractor_name="E2E",
                    joining_date=date.today(),
                    contact_no="9000000001",
                    emergency_contact="9000000002",
                    aadhaar_last4="1111",
                    photo_path="",
                    status="Active",
                ),
                Associate(
                    associate_no="WF-A-9002",
                    associate_id="E2E-ASSOCIATE-OLDER",
                    name="Browser Older",
                    contractor_name="E2E",
                    joining_date=date.today() - timedelta(days=10),
                    contact_no="9000000003",
                    emergency_contact="9000000004",
                    aadhaar_last4="2222",
                    photo_path="",
                    status="Active",
                ),
                Visitor(
                    visitor_no="WF-V-9001",
                    visitor_id="E2E-VISITOR-ACTIVE",
                    name="Browser Active Visitor",
                    company_name="E2E",
                    location="Test",
                    host="Host",
                    purpose="Browser journey",
                    contact_no="9000000005",
                    aadhaar_last4="3333",
                    registration_timestamp=now,
                    expiration_timestamp=now + timedelta(days=1),
                    status="Active",
                ),
                Visitor(
                    visitor_no="WF-V-9002",
                    visitor_id="E2E-VISITOR-INACTIVE",
                    name="Browser Inactive Visitor",
                    company_name="E2E",
                    location="Test",
                    host="Host",
                    purpose="Browser journey",
                    contact_no="9000000006",
                    aadhaar_last4="4444",
                    registration_timestamp=now - timedelta(days=1),
                    expiration_timestamp=now + timedelta(days=1),
                    status="Inactive",
                ),
            ]
        )
        db.commit()
    engine.dispose()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "manage.py", "runserver", f"127.0.0.1:{port}", "--noreload"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        import urllib.request

        for _ in range(120):
            if process.poll() is not None:
                raise RuntimeError("Workforce 360 browser test server exited during startup")
            try:
                urllib.request.urlopen(base + "/api/health", timeout=1).close()
                break
            except Exception:
                time.sleep(0.25)
        else:
            raise RuntimeError("Workforce 360 browser test server did not become ready")
        yield base
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def test_admin_search_visitor_defaults_and_role_navigation(browser_server):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto(browser_server)
        page.locator("#login-username").fill("browser-admin")
        page.locator("#login-password").fill("Browser-Only-Password-123!")
        page.locator("#login-submit").click()
        associate_group = page.locator('[data-nav-group="associate-management"] .nav-group-toggle')
        assert associate_group.get_attribute("aria-expanded") == "false"
        associate_group.click()
        page.locator('[data-page="associates"]').wait_for()

        page.locator('[data-page="associates"]').click()
        page.locator("#associate-rows tr").first.wait_for()
        assert page.locator("#associate-rows tr").first.inner_text().find("Browser Newest") >= 0
        page.locator("#associate-search").fill("9000000003")
        page.wait_for_function("document.querySelectorAll('#associate-rows tr').length === 1")
        assert "Browser Older" in page.locator("#associate-rows").inner_text()

        page.locator('[data-page="visitors"]').click()
        page.locator("#visitor-rows tr").first.wait_for()
        visitor_rows = page.locator("#visitor-rows").inner_text()
        assert "Browser Active Visitor" in visitor_rows
        assert "Browser Inactive Visitor" not in visitor_rows
        page.locator("#visitor-search").fill("9000000005")
        page.wait_for_function("document.querySelectorAll('#visitor-rows tr').length === 1")
        assert "Browser Active Visitor" in page.locator("#visitor-rows").inner_text()
        assert page.locator("#visitor-date-mode").input_value() == "today"
        page.locator("#visitor-search").fill("")
        page.locator("#visitor-date-mode").select_option("yesterday")
        page.locator("#visitor-apply-date").click()
        page.wait_for_function("document.querySelector('#visitor-applied-period').innerText.includes('Yesterday (')")
        assert "Browser Inactive Visitor" in page.locator("#visitor-rows").inner_text()
        page.reload()
        page.locator("#visitor-date-mode").wait_for()
        assert page.locator("#visitor-date-mode").input_value() == "yesterday"
        page.locator("#visitor-filter-reset").click()
        page.wait_for_function("document.querySelector('#visitor-applied-period').innerText.includes('Today (')")
        assert "Today (" in page.locator("#visitor-applied-period").inner_text()
        assert "Browser Active Visitor" in page.locator("#visitor-rows").inner_text()

        page.locator('[data-page="gate-scanner"]').click()
        page.locator('#gate-form input[name="qr_code"]').evaluate('input => input.value = "E2E-ASSOCIATE-ACTIVE"')
        page.locator("#gate-form").evaluate(
            "form => form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}))"
        )
        page.locator("#gate-result").wait_for(state="visible")
        assert "Entry Accepted" in page.locator("#gate-result").inner_text()

        page.get_by_role("button", name="Manual Exit").click()
        manual_dialog = page.get_by_role("alertdialog")
        assert "Associates may exit from 22:00 site time" in manual_dialog.inner_text()
        assert "visitors from 20:00 site time" in manual_dialog.inner_text()
        assert manual_dialog.get_by_role("table", name="People currently inside").is_visible()
        manual_input = manual_dialog.get_by_label("Current Associate ID, Associate No., Visitor ID, or QR credential")
        manual_input.fill("WFQ-UNKNOWN-MANUAL")
        manual_dialog.get_by_role("button", name="Process Exit").click()
        page.wait_for_function(
            "document.querySelector('[role=alertdialog] [role=alert]').innerText.includes('No current associate')"
        )
        assert manual_input.input_value() == "WFQ-UNKNOWN-MANUAL"
        manual_dialog.get_by_role("button", name="Close").click()

        page.route(
            "**/api/gate/manual-exit",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body='{"accepted":true,"event_type":"EXIT","reason":"MANUAL_EXIT_ACCEPTED",'
                '"message":"Manual exit processed for Browser Newest (associate).",'
                '"person":{"person_type":"ASSOCIATE","person_id":"E2E-ASSOCIATE-ACTIVE",'
                '"name":"Browser Newest","status":"Active"},"entry_time":null,"transaction_id":999}',
            ),
        )
        page.get_by_role("button", name="Manual Exit").click()
        successful_dialog = page.get_by_role("alertdialog")
        successful_dialog.get_by_label("Current Associate ID, Associate No., Visitor ID, or QR credential").fill(
            "WF-A-9001"
        )
        with (
            page.expect_response(lambda response: "/api/gate/transactions?today_only=1" in response.url),
            page.expect_response(lambda response: response.url.endswith("/api/gate/inside")),
        ):
            successful_dialog.get_by_role("button", name="Process Exit").click()
        assert "Manual exit processed" in successful_dialog.get_by_role("alert").inner_text()
        successful_dialog.get_by_role("button", name="Close").click()
        assert "Exit Accepted" in page.locator("#gate-result").inner_text()

        page.locator('[data-page="canteen"]').click()
        page.locator('#canteen-form input[name="qr_code"]').evaluate('input => input.value = "E2E-ASSOCIATE-ACTIVE"')
        page.locator("#canteen-form").evaluate(
            "form => form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}))"
        )
        page.locator("#canteen-result").wait_for(state="visible")

        page.locator('.navitem[data-page="gate-history"]').click()
        page.locator("#gate-history-rows tr").first.wait_for()
        page.locator('.navitem[data-page="canteen-transactions"]').click()
        page.locator("#page-canteen-transactions").wait_for(state="visible")
        # An empty tbody has no visible area until the first transaction exists.
        page.locator("#canteen-transaction-rows").wait_for(state="attached")

        assert page.locator('.navitem[data-page="gate-scanner"]').count() == 1
        page.locator("#logout").click()
        page.locator("#login-form").wait_for()

        for username, hidden_page, visible_page in (
            ("browser-gate", "associates", "gate-scanner"),
            ("browser-canteen", "gate-scanner", "canteen"),
        ):
            page.locator("#login-username").fill(username)
            page.locator("#login-password").fill("Browser-Only-Password-123!")
            page.locator("#login-submit").click()
            page.locator(f'.navitem[data-page="{visible_page}"]').wait_for()
            assert page.locator(f'.navitem[data-page="{hidden_page}"]').count() == 0
            page.locator("#logout").click()
            page.locator("#login-form").wait_for()
        browser.close()


def test_attendance_overview_navigation_periods_export_and_restore(browser_server):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.goto(browser_server)
        page.locator("#login-username").fill("browser-admin")
        page.locator("#login-password").fill("Browser-Only-Password-123!")
        page.locator("#login-submit").click()

        associate_group = page.locator('[data-nav-group="associate-management"] .nav-group-toggle')
        assert associate_group.get_attribute("aria-expanded") == "false"
        associate_group.click()
        page.locator('[data-page="attendance"]').click()
        page.locator("#att-chart svg").wait_for()
        assert page.locator("#header-breadcrumb").text_content().strip() == "Workforce360 · Attendance Overview"
        assert "Provisional rate" in page.locator(".att-footer-text").text_content()
        assert "not an ABB policy" in page.locator(".att-footer-text").text_content()
        assert "No Entry Recorded" in page.locator(".att-legend").text_content()
        assert "Absent/No Entry" not in page.locator(".att-legend").text_content()

        with page.expect_response(lambda response: "/api/attendance/overview?period=month" in response.url):
            page.locator('[data-att-period="month"]').first.click()
        page.locator("#att-chart svg").wait_for()
        assert page.locator('[data-att-period="month"]').first.get_attribute("aria-pressed") == "true"

        with page.expect_download() as download_info:
            page.locator("#att-export").click()
        assert download_info.value.suggested_filename.startswith("attendance-table-month-")

        page.reload()
        page.locator("#page-attendance").wait_for(state="visible")
        assert page.locator("#header-breadcrumb").text_content().strip() == "Workforce360 · Attendance Overview"
        assert (
            page.locator('[data-nav-group="associate-management"] .nav-group-toggle').get_attribute("aria-expanded")
            == "true"
        )
        assert page_errors == []
        browser.close()


def test_waitress_wsgi_health_endpoint(tmp_path):
    import json
    import urllib.request

    db_file = tmp_path / "waitress.sqlite3"
    env = os.environ.copy()
    env.update(
        {
            "WIR_ENVIRONMENT": "development",
            "WIR_DEBUG": "false",
            "WIR_DATABASE_URL": f"sqlite:///{db_file.as_posix()}",
            "WIR_SESSION_SECRET": "waitress-test-session-secret-123456789",
            "WIR_ASSOCIATE_ID_SECRET": "waitress-test-associate-secret-123456789",
        }
    )
    subprocess.run([sys.executable, "-m", "backend.migrations.cli", "upgrade"], cwd=ROOT, env=env, check=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-m", "backend.server", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        url = f"http://127.0.0.1:{port}/api/health"
        for _ in range(60):
            if process.poll() is not None:
                logs = process.communicate()[0]
                raise RuntimeError(f"Waitress exited during startup: {logs[-2000:]}")
            try:
                with urllib.request.urlopen(url, timeout=1) as response:
                    assert json.loads(response.read()) == {"status": "ok"}
                    return
            except Exception:
                time.sleep(0.25)
        raise RuntimeError("Waitress did not become ready")
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def test_transaction_date_filter_modes_persist_validate_and_reset(browser_server):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page_errors = []
        api_requests = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.on(
            "request",
            lambda request: api_requests.append(request.url) if "/api/gate/transactions?" in request.url else None,
        )
        page.add_init_script(
            "sessionStorage.setItem('wf-gate-transaction-filters', JSON.stringify({'gate-date-mode':'yesterday'}));"
        )
        page.goto(browser_server)
        page.locator("#login-username").fill("browser-admin")
        page.locator("#login-password").fill("Browser-Only-Password-123!")
        page.locator("#login-submit").click()

        with page.expect_request(
            lambda request: "/api/gate/transactions?" in request.url and "date_mode=today" in request.url
        ):
            page.locator('.navitem[data-page="gate-history"]').click()
        page.locator("#gate-date-mode").wait_for()
        assert page.locator("#gate-date-mode").input_value() == "today"
        page.locator("#gate-date-mode").select_option("custom_range")
        page.locator("#gate-start-date").fill("2030-02-01")
        page.locator("#gate-end-date").fill("2029-01-01")
        page.locator("#gate-apply-date").click()
        assert "End Date" in page.locator("#gate-date-error").inner_text()
        page.locator("#gate-start-date").fill("2024-02-01")
        page.locator("#gate-end-date").fill("2024-02-29")
        page.locator("#gate-apply-date").click()
        page.get_by_text("Applied period: 2024-02-01 – 2024-02-29").wait_for()
        page.locator("#gate-person-search").fill("GATE-TEST")
        page.wait_for_timeout(400)
        assert any(
            "date_mode=custom_range" in url
            and "start_date=2024-02-01" in url
            and "end_date=2024-02-29" in url
            and "person_id=GATE-TEST" in url
            for url in api_requests
        )
        page.reload()
        page.locator("#gate-date-mode").wait_for()
        assert page.locator("#gate-date-mode").input_value() == "custom_range"
        assert page.locator("#gate-start-date").input_value() == "2024-02-01"
        assert page.locator("#gate-end-date").input_value() == "2024-02-29"
        assert page.locator("#gate-person-search").input_value() == "GATE-TEST"
        page.locator("#gate-filter-reset").click()
        assert page.locator("#gate-date-mode").input_value() == "today"
        assert page.locator("#gate-start-date").input_value() == ""
        assert page.locator("#gate-end-date").input_value() == ""
        assert page.locator("#gate-person-search").input_value() == ""

        page.locator('.navitem[data-page="canteen-transactions"]').click()
        page.locator("#canteen-date-mode").wait_for()
        assert page.locator("#canteen-date-mode").input_value() == "today"
        page.locator("#canteen-date-mode").select_option("month")
        page.locator("#canteen-month").select_option("2")
        page.locator("#canteen-year").fill("2024")
        page.locator("#canteen-apply-date").click()
        page.get_by_text("Applied period: February 2024").wait_for()
        page.reload()
        page.locator("#canteen-date-mode").wait_for()
        assert page.locator("#canteen-date-mode").input_value() == "month"
        assert page.locator("#canteen-month").input_value() == "2"
        assert page.locator("#canteen-year").input_value() == "2024"
        page.locator("#canteen-filter-reset").click()
        assert page.locator("#canteen-date-mode").input_value() == "today"
        assert page_errors == []
        browser.close()


def test_dashboard_daily_activity_cards_and_date(browser_server):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.goto(browser_server)
        page.locator("#login-username").fill("browser-admin")
        page.locator("#login-password").fill("Browser-Only-Password-123!")
        page.locator("#login-submit").click()

        page.locator("#daily-activity-date").wait_for()
        page.wait_for_function(
            "() => { const value = document.querySelector('#daily-visitors-today'); "
            "return value && value.textContent !== String.fromCharCode(8212); }"
        )
        cards = page.locator("#daily-summary .stat-card")
        assert cards.count() == 4
        labels = ["Associates on site", "Visitors on site", "Canteen transactions", "Visitors today"]
        for label, card in zip(labels, cards.all()):
            assert label.upper() in card.inner_text()
        date_label = page.locator("#daily-activity-date").inner_text()
        assert len(date_label.split()) == 4
        assert page.get_by_text("Recent Activity", exact=True).count() == 0
        assert page.get_by_text("Gate Entries", exact=True).count() == 0
        assert page.get_by_text("Gate Exits", exact=True).count() == 0

        page.locator('[data-nav-group="associate-management"] .nav-group-toggle').click()
        page.locator('.navitem[data-page="associates"]').click()
        replace_button = page.get_by_role("button", name="Replace ID & QR").first
        replace_button.wait_for()
        assert page.get_by_role("button", name="Regenerate QR").count() == 0
        assert page.get_by_role("button", name="Revoke QR").count() == 0
        replace_button.click()
        dialog = page.get_by_role("alertdialog")
        assert "current Associate ID and QR credential will become invalid" in dialog.inner_text()
        dialog.get_by_role("button", name="Cancel").click()
        assert page.get_by_role("alertdialog").count() == 0
        browser.close()
