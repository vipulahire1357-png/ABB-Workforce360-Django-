# Workforce360 release hardening

## Verdict

**READY FOR TARGET-ENVIRONMENT VALIDATION**

Local automated checks passed. Corporate HTTPS, physical scanners, target service permissions and the actual installation package remain unverified. No production deployment was performed.

## Findings and changes

The [initial audit](release-audit.md) records the baseline and confirmed defects.

- Gate and Canteen now share a continuous camera lifecycle. A single stream and decoder loop are reused. The scanner locks submissions, suppresses visible credentials until two clear frames, and accepts a distinct credential immediately. Native BarcodeDetector remains preferred, with bounded JPEG uploads to the existing zxing-cpp endpoint when unavailable or failing.
- Pending camera requests are invalidated on closure. Navigation, logout, access denial and page exit release camera resources. Photo capture and crop dialogs share cleanup and close controls. Preview object URLs are revoked.
- Scan responses retain the last result independently of camera status. An uncertain POST pauses scanning, refreshes activity and requires operator verification. A session-storage marker preserves the warning after refresh. Submitted transactions are never automatically retried.
- Unknown credentials are stored as bounded hash references. Historical unknown and mismatched QR references are redacted on output without rewriting records. Existing SQLite BEGIN IMMEDIATE transactions, business rules, roles and CSRF remain in place.
- Corrected Canteen activity refresh, added shared accessible close buttons and focus handling, and retained existing styles and themes. Read requests are cancelled on navigation or replacement. Dashboard polling stops when leaving the page.
- Fixed the manual-exit regression with a temporary test-only Fernet key. Alembic resolves migrations relative to the project configuration. The project .env is resolved from the application root.

## Files

| Files | Reason |
| --- | --- |
| webapp/static/webapp/app.js, app.css | Scanner and camera lifecycle, feedback, dialogs, read cancellation and shared styling |
| webapp/templates/webapp/index.html, login.html | Activity refresh binding, status and asset versions |
| webapp/views.py | Safe historical output and JSON body validation |
| backend/services/identity.py, gate.py, canteen.py | Bounded unknown audit references |
| backend/config.py, alembic.ini | Project-relative configuration and migration paths |
| tests/test_django_web.py, tests/test_scan_integrity.py | Isolated key, concurrency, redaction and working-directory regressions |
| e2e/test_workforce360_browser.py | Controlled camera and decoder tests |
| docs/release-audit.md, docs/release-hardening.md | Audit and release instructions |

No application files or database records were removed. No migrations, dependencies or PDF designs were added or changed. No Git operations were performed.

## Evidence

- Baseline Python suite, isolated SQLite and uploads, 107 passed and 1 failed with the reported missing QR key.
- Final Python suite, 111 passed.
- Final Playwright suite, 11 passed. Includes native and fallback decoding, accepted and rejected scans, repeated and distinct codes, removal, slow and uncertain responses, camera cancellation, photo capture and crop cleanup, permission denial, session expiry, navigation, refresh, role navigation and tablet viewport.
- Python compilation and Ruff lint passed. Ruff formatting passed for the supported deployment/tooling scope.
- Django system checks passed. Production deployment checks exited successfully with W005 and W021 warnings for HSTS subdomains and preload. These remain deliberately disabled pending domain-wide approval.
- Alembic upgrade and check passed at 0006_associate_credential_replacement on isolated databases.
- Waitress health smoke passed. A clean source copy started from a different working directory with synthetic configuration. Collectstatic and isolated backup/restore passed.
- Existing sample PDF previews were visually reviewed. They showed sample identities and placeholder images. No PDF files were changed.
- Local Windows ACL inspection found inherited broad access on .env, database and upload paths. Restrict target ACLs and verify backup permissions before production use. No ACLs were changed because the target service identity is unknown.

The source-copy smoke test used the existing virtual environment and synthetic data. No standalone installer, executable or release archive was present to validate or replace. No GitHub Actions run was initiated. Sustained physical-camera performance and target-host resource usage remain unmeasured.

## Upgrade and rollback

1. Retain the current working package and record the deployed version. Stop the service and pause scheduled tasks for the upgrade window.
2. Create and verify an off-host backup with the existing backup command. Preserve the original environment configuration and encryption keys in the approved secret store. Verify an isolated restore.
3. Stage the updated application files and static assets using the existing deployment process. Exclude .env, databases, uploads, backups and personal data from reusable packages. Keep runtime paths and keys unchanged.
4. Use the existing virtual environment and requirements. Run python -m backend.migrations.cli check, python manage.py check --deploy and python manage.py collectstatic --noinput. This update requires no new migration.
5. Start the existing service behind the approved HTTPS proxy. Verify /api/health, static assets, login and role access. Run the acceptance checks below before resuming scheduled tasks.
6. For rollback, stop the service and tasks, restore the previous application and static assets, and restart with the same runtime data and keys. If data recovery is required, restore the verified pre-upgrade archive into a new directory and repoint the stopped service after review. Preserve any post-upgrade transactions for reconciliation. Never overwrite live data during a restore rehearsal.

## Target acceptance checklist

- [ ] Confirm approved HTTPS certificate trust, proxy headers, LAN or Wi-Fi access and supported browsers on the company laptop and Gate/Canteen devices.
- [ ] Restrict database, upload, secret and backup access to approved identities. Verify storage encryption and backup location.
- [ ] Scan physical associate and visitor cards consecutively on both devices. Hold one card in view, remove it, then present it again. Check accepted and rejected feedback.
- [ ] Run Gate and Canteen simultaneously. Confirm cooldown, meal windows, duplicate meal rejection, inactive/expired rejection and history counts.
- [ ] Interrupt the network during a scan. Verify the unknown-outcome warning, inspect recent activity, and verify before continuing.
- [ ] Check camera permission denial, close, navigation, logout, refresh and restart. Verify tablet layout, keyboard focus and both themes.
- [ ] Verify registration, cropping, credential replacement, PDF printing, Manual Exit, scheduled System Exit, reports and role restrictions.
- [ ] Restart the application and verify persistence. Rehearse backup recovery in an isolated environment and confirm rollback readiness.

## Reference patterns

The requested projects were reviewed for QR check-in/out, visitor validation, attendance records, scanner start/stop and server-side duplicate handling. The existing implementation retains its own dependencies and policy rules.

- [Employee attendance](https://github.com/mohsiniscoding/employee-attendance-django)
- [Frappe HR](https://docs.frappe.io/hr/employee-checkin)
- [Visitor entry](https://github.com/Jayveersinh814/smart-visitor-entry-system)
- [ZXing browser](https://github.com/zxing-js/browser)
- [html5-qrcode](https://github.com/mebjas/html5-qrcode)
- [pretix check-in algorithms](https://docs.pretix.eu/dev/development/algorithms/checkin.html)
