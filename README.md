# Workforce360

Workforce360 is an enterprise workforce operations application built with Django, SQLAlchemy, and SQLite. It manages associate records, same-day visitor passes, gate entry and exit enforcement, canteen meal tracking, revocable QR credentials, and two-sided CR80 identity-card PDF generation.

## System diagrams

The editable PowerPoint contains a component architecture diagram and a UML domain model. The PNG previews below are exported from those slides.

[Download the editable UML PowerPoint](docs/diagrams/Workforce360-UML.pptx)

### Application architecture

![Workforce360 application architecture](docs/diagrams/workforce360-architecture.png)

### Domain model

![Workforce360 UML domain model](docs/diagrams/workforce360-domain-model.png)

## Features

- **Associate management (`ADMIN`):** Register associates with JPEG photo upload (or live camera capture and interactive crop, ≤ 200 KB), sequential numbers (`WF-A-1`, `WF-A-2`, …), HMAC-SHA256 identifiers (`WFQ-…`), status toggling (`Active` / `Inactive`), server-sorted paginated listings, and contact/name search.
- **Duplicate prevention & Aadhaar protection:** Contact number and Aadhaar uniqueness enforced at the database/application level. Aadhaar numbers are Fernet-encrypted at rest, masked (`XXXX XXXX 1234`) in API responses, never exposed in QR codes, logs, or HTML, and verified fail-closed on duplicate checks.
- **Revocable QR credentials:** Newly registered associates receive versioned random QR tokens (`WFQR<version>-…`) stored only as SHA-256 hashes (`qr_token_hash`) for scanner verification and Fernet-encrypted (`qr_token_encrypted`) for card reprinting. Legacy printed cards continue to work as `LEGACY` credentials until an administrator triggers **Regenerate QR** or **Revoke QR**, with all lifecycle events recorded in `associate_qr_credential_events` without storing bearer tokens.
- **Visitor management (`ADMIN`, `GATE`):** Register visitors (`WF-V-…`, `VIS-…`) with an `ABB` / `Other` company selector, optional photo, and automatic pass expiration at `23:59:59` on the registration day in the configured site timezone (`Asia/Kolkata` by default).
- **Gate operations & reporting (`ADMIN`, `GATE`):**
  - Daily single `ENTRY` → `EXIT` cycle with a 10-minute minimum dwell interval between entry and exit.
  - Time-restricted manual exit (`Remark: Manual Exit`) after `22:00` IST for associates and after `20:00` IST for visitors.
  - Browser camera QR scanning with a server-side `POST /api/qr/decode` (`zxing-cpp`) fallback, filterable/paginated gate history with filter resets, and SQL-ranked presence reporting (`ROW_NUMBER()` over partial index `ix_gate_presence_person_scan`).
- **Canteen operations (`ADMIN`, `CANTEEN`):** Four daily meal windows in site time (Breakfast `07:00–09:00`, Lunch `11:00–14:00`, Supper `15:00–18:00`, Dinner `19:00–21:00` IST), requiring an `Active` status, a qualifying same-day `ACCEPTED` gate `ENTRY`, and enforcing one accepted scan per meal per person per day.
- **Identity-card PDFs:** Two-sided CR80 (`54 mm × 86 mm`) associate and visitor PDFs with Workforce360 branding, portrait fitting, and embedded QR codes via ReportLab.
- **Security & authentication hardening:**
  - Operator roles (`ADMIN`, `GATE`, `CANTEEN`) with Argon2 password hashing (automatic rehash on login), signed-cookie sessions (8-hour lifetime, `HttpOnly`, `SameSite=Strict`), and strict CSRF protection.
  - Database-backed login throttling (`auth_login_attempts`) using hashed user/source buckets (10 failures per username or 30 per source IP within 10 minutes triggers a 5-minute cooldown with HTTP `429` and `Retry-After`).
  - Safe DOM text rendering in the frontend, least-privilege response filtering by role, and structured JSON logging to stdout without PII or secrets.

## Architecture

- **Web & HTTP layer (`workforce360/`, `webapp/`):** Django 5.2 serves templates, static vanilla JavaScript/CSS (`webapp/static/webapp/`), session cookies, CSRF protection, and role-guarded JSON/file endpoints.
- **Domain & persistence layer (`backend/`):** SQLAlchemy 2.0 ORM models and domain services backed by SQLite (WAL mode, `foreign_keys=ON`, `busy_timeout=30000`, and `BEGIN IMMEDIATE` write serialization on critical scan/registration paths). Alembic manages versioned schema migrations (`0001` through `0005`). Uploaded associate and visitor photos live outside the database under `data/uploads/`.
- **Deployment model:** Designed for on-premises deployment. Development `manage.py runserver` binds exclusively to loopback (`127.0.0.1` / `localhost`) and is blocked when `WIR_ENVIRONMENT=production`. Production runs Waitress (`python -m backend.server`) bound to loopback behind an HTTPS reverse proxy (e.g., Nginx).

### Main directories

| Path | Purpose |
| --- | --- |
| `workforce360/` | Django settings, URL routing, and WSGI entry point |
| `webapp/` | Django views, forms, templates, static assets (`app.js`, `app.css`), and local `runserver` command |
| `backend/` | Configuration (`config.py`), SQLAlchemy setup/models (`db.py`, `models.py`), schemas, JSON logging, backup (`backup.py`), Waitress runner (`server.py`), and `create_admin.py` |
| `backend/services/` | Domain logic for gate, canteen, identity/QR tokens, Aadhaar verification & key rotation, login throttling, visitors, photos, timezone, and PDF cards |
| `backend/migrations/` | Alembic environment, CLI (`cli.py`), and versioned revisions (`0001`–`0005`) |
| `assets/` | Source logo assets used by PDF card generation |
| `data/` | Local SQLite database, runtime metadata, and uploaded photos (ignored by Git) |
| `deploy/` | Nginx reverse-proxy example, Linux `systemd` service/backup timer units, and Windows Task Scheduler backup scripts |
| `scripts/` | Deployment HTTPS verification (`verify_deployment.py`) and synthetic SQLite query/gate-report benchmarks |
| `tests/` | Domain unit tests (`test_core.py`) and Django API/role/security regression tests (`test_django_web.py`) |
| `e2e/` | Playwright Chromium browser tests and Waitress WSGI smoke tests (`test_workforce360_browser.py`) |
| `docs/` | Editable UML PowerPoint, exported architecture/domain PNGs, and production hardening audit (`production-hardening-audit.md`) |

## Requirements

- Python 3.11 or newer (tested with Python 3.11+ and 3.12 in CI)
- Git
- PowerShell on Windows, or a POSIX-compatible shell
- No Node.js or frontend package manager is needed to run the application

## Local setup

> [!IMPORTANT]
> Always activate the virtual environment **before** running any project command, or prefix every command with the full venv Python path (e.g., `.\.venv\Scripts\python.exe` on Windows).

### Windows PowerShell

```powershell
Copy-Item .env.example .env
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### macOS or Linux

```sh
cp .env.example .env
python -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

### Configure secrets and environment variables

Edit `.env` before starting. Set unique random values of at least 32 bytes for:

- `WIR_SESSION_SECRET`
- `WIR_ASSOCIATE_ID_SECRET` (falls back to `WIR_WORKER_ID_SECRET` for backward compatibility)

Keep the same associate secret for an existing database because generated associate IDs (`WFQ-…`) depend on it. Visitor IDs (`VIS-…`) use `WIR_VISITOR_ID_SECRET` when configured; otherwise they use the associate ID secret.

Set `WIR_AADHAAR_ENCRYPTION_KEY` to a Fernet key before registering records that contain Aadhaar data. In production, also set a separate `WIR_QR_ENCRYPTION_KEY` so issued versioned QR tokens can be decrypted for card reprinting while only their SHA-256 hashes are used for scanner lookup (in non-production environments, QR encryption falls back to `WIR_AADHAAR_ENCRYPTION_KEY` if `WIR_QR_ENCRYPTION_KEY` is unset). Generate each key independently with:

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

# macOS or Linux
.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep both keys in the deployment secret store and back them up securely. Losing `WIR_AADHAAR_ENCRYPTION_KEY` prevents duplicate verification and decryption; losing `WIR_QR_ENCRYPTION_KEY` prevents reprinting active QR cards (though scanners still validate stored hashes), requiring administrators to regenerate affected QR credentials.

#### Rotating the Aadhaar encryption key

1. Create and verify a backup first.
2. Put the new primary key in `WIR_AADHAAR_ENCRYPTION_KEY` and the old key(s) (comma-separated) in `WIR_AADHAAR_ENCRYPTION_KEY_PREVIOUS`.
3. Run `python -m backend.services.rotate_aadhaar_key` — this re-encrypts associates and visitors in batches of 500 inside a single `BEGIN IMMEDIATE` transaction, verifying each re-encrypted value and rolling back everything on any error.
4. Remove `WIR_AADHAAR_ENCRYPTION_KEY_PREVIOUS` and restart the service.

#### Configuration reference (`WIR_*`)

| Variable | Description | Default / Notes |
| --- | --- | --- |
| `WIR_DATABASE_URL` | SQLAlchemy database URL | `sqlite:///./data/wir.sqlite3` |
| `WIR_ENVIRONMENT` | `development`, `test`, or `production` | `development` |
| `WIR_DEBUG` | Explicit Django debug toggle (`production` rejects `true`) | `false` (`.env.example` sets `true` for dev) |
| `WIR_ALLOWED_HOSTS` | Comma-separated production host names (required in production) | `127.0.0.1,localhost` when unset |
| `WIR_CSRF_TRUSTED_ORIGINS` | Comma-separated `https://` origins for cross-origin deployments | Empty |
| `WIR_COOKIE_SECURE` | Require HTTPS for session and CSRF cookies | `false` (`true` enforced in production) |
| `WIR_HSTS_SECONDS` | Production HSTS lifetime in seconds | `31536000` (1 year) |
| `WIR_HSTS_INCLUDE_SUBDOMAINS` | Apply HSTS to subdomains (enable only after confirming HTTPS everywhere) | `false` |
| `WIR_SECURE_PROXY_SSL_HEADER` | Trust `X-Forwarded-Proto: https` (enable only behind a trusted proxy) | `false` |
| `WIR_SITE_TIMEZONE` | Site timezone for visitor expiry, gate rules, and meal windows | `Asia/Kolkata` |
| `WIR_UPLOAD_DIR` | Associate photo storage | `./data/uploads/associates` |
| `WIR_VISITOR_UPLOAD_DIR` | Visitor photo storage | `./data/uploads/visitors` |
| `WIR_LOGO_PATH` | Logo file used by generated ID cards | `./assets/workforce360-logo.svg` |
| `WIR_FONT_DIR` | Optional directory containing `Vera.ttf` and `VeraBd.ttf` | ReportLab bundled fonts |
| `WIR_BACKUP_DIR` | Restricted off-host/separate-volume backup destination | Required by `backend.backup` |
| `WIR_BACKUP_RETENTION_DAYS` | Age-based backup archive retention in days | `30` |

Paths can be relative to the repository root or absolute. Keep the database and uploads in persistent storage. Never commit `.env`, `secrets.md`, database files, or real photos.

Production startup validates all required secrets (including `WIR_AADHAAR_ENCRYPTION_KEY` and `WIR_QR_ENCRYPTION_KEY`), `WIR_ALLOWED_HOSTS`, `WIR_DEBUG=false`, `WIR_COOKIE_SECURE=true`, HTTPS-only `WIR_CSRF_TRUSTED_ORIGINS`, positive `WIR_HSTS_SECONDS`, and confirms the Alembic database revision is at `head`.

### Create an operator account

For a new installation, create an administrator or role-specific operator:

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe -m backend.create_admin

# macOS or Linux
.venv/bin/python -m backend.create_admin
```

The command prompts for a username, role (`ADMIN`, `GATE`, or `CANTEEN`), and a password of at least 14 characters. Existing installations should keep their existing accounts and secrets.

### Start the application

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe manage.py runserver

# macOS or Linux
.venv/bin/python manage.py runserver
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). To choose another local port:

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe manage.py runserver 8010

# macOS or Linux
.venv/bin/python manage.py runserver 8010
```

In development mode, startup validates required secrets, initializes missing tables, and applies Alembic migrations (`0001`–`0005`), then binds the server to loopback (`127.0.0.1`).

## Role access

| Role | Main access |
| --- | --- |
| `ADMIN` | Dashboard, associate management (list, register, status, ID cards, QR regenerate/revoke), visitor management, gate operations and reports, canteen operations and reports |
| `GATE` | Visitor management, gate operations and reports; associate lookup/scan results expose only workflow-minimum fields (`associate_id`, `associate_no`, `name`, `status`) |
| `CANTEEN` | Canteen operations and reports; associate lookup/scan results expose only workflow-minimum fields (`associate_id`, `associate_no`, `name`, `status`) |

## API overview

All paths are relative to the server root. Protected routes require an authenticated session and one of the listed roles; state-changing routes enforce Django CSRF validation.

| Route | Purpose | Roles |
| --- | --- | --- |
| `GET /api/health` | Database connectivity health check | Public |
| `POST /api/auth/login` | Start an operator session (rate-limited on repeated failures) | Public |
| `GET /api/auth/me`, `POST /api/auth/logout` | Read current session + CSRF token or sign out | Signed-in |
| `GET /api/summary` | Associate total/active/inactive counts | `ADMIN`, `GATE`, `CANTEEN` |
| `POST /api/qr/decode` | Decode a QR code from an uploaded JPEG/PNG camera frame (`zxing-cpp`) | `ADMIN`, `GATE`, `CANTEEN` |
| `GET/POST /api/associates` | Paginated, sorted/filtered list or register associates | `ADMIN` |
| `GET /api/associates/search`, `GET /api/associates/{id}` | Minimal associate lookup; full PII returned for `ADMIN` only | `ADMIN`, `GATE`, `CANTEEN` |
| `POST/PATCH /api/associates/{id}/status` | Update associate status (`Active` / `Inactive`) | `ADMIN` |
| `GET /api/associates/{id}/photo` | Associate portrait JPEG | `ADMIN`, `GATE`, `CANTEEN` |
| `GET /api/associates/{id}/id-card` | Generate two-sided associate ID card PDF | `ADMIN` |
| `POST /api/associates/{id}/qr-credential` | Regenerate (`action: "regenerate"`) or revoke (`action: "revoke"`) QR credential | `ADMIN` |
| `POST /api/gate/scan`, `GET /api/gate/transactions`, `GET /api/gate/report` | Gate QR scans, paginated history, and daily presence report | `ADMIN`, `GATE` |
| `POST /api/gate/manual-exit` | Time-restricted manual exit (associates ≥ 22:00, visitors ≥ 20:00 IST) | `ADMIN`, `GATE` |
| `GET/POST /api/visitors`, `GET /api/visitors/{id}` | Visitor registration, expiration sweep, and lookup | `ADMIN`, `GATE` |
| `GET /api/visitors/{id}/photo`, `GET /api/visitors/{id}/id-card` | Visitor photo or two-sided PDF pass | `ADMIN`, `GATE` |
| `POST /api/canteen/scan`, `GET /api/canteen/transactions`, `GET /api/canteen/report` | Canteen scans, paginated history, and per-meal daily report | `ADMIN`, `CANTEEN` |

### Backward-compatible aliases

The following `/api/workers/` routes are maintained as aliases for backward compatibility with existing integrations:

| Alias | Target |
| --- | --- |
| `/api/workers` | `/api/associates` |
| `/api/workers/search` | `/api/associates/search` |
| `/api/workers/{id}` | `/api/associates/{id}` |
| `/api/workers/{id}/status` | `/api/associates/{id}/status` |
| `/api/workers/{id}/photo` | `/api/associates/{id}/photo` |
| `/api/workers/{id}/id-card` | `/api/associates/{id}/id-card` |
| `/api/workers/{id}/qr-credential` | `/api/associates/{id}/qr-credential` |

> [!NOTE]
> New associate cards use random versioned QR tokens (`WFQR1-…`). Existing printed associate cards continue to work after migration as `LEGACY` credentials. Administrators can use **Regenerate QR** to issue and download a new card (immediately invalidating the previous card) or **Revoke QR** to invalidate a credential without issuing a replacement. Plan a staged reissue with site operators before regenerating legacy cards.

## Canteen meal schedule

| Meal | Time Window (IST) |
| --- | --- |
| Breakfast | 07:00 AM – 09:00 AM |
| Lunch | 11:00 AM – 02:00 PM |
| Supper | 03:00 PM – 06:00 PM |
| Dinner | 07:00 PM – 09:00 PM |

Each meal can be scanned only once per person per day. Scans outside meal windows are rejected, and a qualifying same-day `ACCEPTED` gate `ENTRY` is required.

## Database migrations (Alembic)

Schema changes are versioned in `backend/migrations/versions/`:

| Revision | Purpose |
| --- | --- |
| `0001_legacy_sqlite_baseline` | Adopts legacy SQLite tables, creates `auth_login_attempts`, adds compatibility columns, and migrates `WORKER` → `ASSOCIATE` |
| `0002_chronological_listing_indexes` | Adds composite indexes for descending chronological listings and date filters |
| `0003_gate_report_presence_index` | Adds partial index `ix_gate_presence_person_scan` for fast SQL-ranked gate presence queries |
| `0004_secure_associate_qr_credentials` | Adds hashed/encrypted versioned QR credential columns, `associate_qr_credential_events` audit table, and Aadhaar last-4 indexes |
| `0005_canteen_person_id_and_associate_default` | Renames `canteen_transactions.worker_id` to `person_id` and sets `person_type` server default to `ASSOCIATE` |

Management commands:

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe -m backend.migrations.cli current
.\.venv\Scripts\python.exe -m backend.migrations.cli upgrade
.\.venv\Scripts\python.exe -m backend.migrations.cli check

# macOS or Linux
.venv/bin/python -m backend.migrations.cli current
.venv/bin/python -m backend.migrations.cli upgrade
.venv/bin/python -m backend.migrations.cli check
```

Before running upgrades on a production copy, create and verify a backup. Production startup runs `check` and fails closed if the schema revision is behind; it never applies migrations automatically.

## Tests, linting, and benchmarks

Install the test, lint, and Playwright dependencies:

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe -m pip install -r requirements-test.txt
.\.venv\Scripts\python.exe -m playwright install chromium

# macOS or Linux
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m playwright install chromium
```

Run checks, unit/API tests, linter, and browser E2E tests (matching `.github/workflows/workforce360-ci.yml`):

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe -m compileall -q backend webapp workforce360 tests e2e scripts
.\.venv\Scripts\python.exe -m ruff check backend webapp workforce360 tests e2e scripts
.\.venv\Scripts\python.exe -m ruff format --check backend/migrations backend/backup.py backend/server.py e2e scripts
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe -m pytest tests/ -q --basetemp=.pytest-work
.\.venv\Scripts\python.exe -m pytest e2e/ -q --basetemp=.pytest-work-e2e
```

Synthetic SQLite performance benchmarks (isolated temporary databases):

```sh
.\.venv\Scripts\python.exe scripts/benchmark_listing_queries.py
.\.venv\Scripts\python.exe scripts/benchmark_gate_report.py --people 50000
```

All tests use isolated databases and temporary files and do not touch the local `data/wir.sqlite3` database.

## Data and backups

The default database is `data/wir.sqlite3`; uploaded associate and visitor photos are stored under `data/uploads/`. Set `WIR_BACKUP_DIR` to a restricted off-host mount or separate backup volume (never inside live database/upload directories) and run:

```powershell
.\.venv\Scripts\python.exe -m backend.backup
```

The utility uses SQLite's online backup API (`sqlite3.Connection.backup`), archives associate and visitor photos into `workforce360-<timestamp>.zip`, records SHA-256 checksums in `manifest.json`, verifies archive CRC and SQLite `PRAGMA integrity_check` on the extracted snapshot, sets owner-only (`0600`) permissions on POSIX, and prunes archives older than `WIR_BACKUP_RETENTION_DAYS` (30 days by default).

For an isolated recovery rehearsal (which refuses to overwrite an existing directory):

```sh
python -m backend.migrations.cli restore --archive <archive.zip> --target <new-empty-folder>
```

Point a stopped recovery instance at the restored database and upload directories, then exercise login and the primary scan workflows. To roll back an application release, stop the service and point it to the verified pre-upgrade backup copy; never test restoration over the live database. Revisions `0002`–`0005` provide reversible Alembic downgrades, while the legacy baseline `0001` is rolled back by restoring its verified pre-upgrade backup rather than destructive schema reversal.

### Scheduled backups

- **Linux (`systemd`):** Customize and install `deploy/systemd/workforce360-backup.service` and `deploy/systemd/workforce360-backup.timer`, set `WIR_BACKUP_DIR` in the root-readable environment file, then run `systemctl enable --now workforce360-backup.timer` and `systemctl list-timers`.
- **Windows (Task Scheduler):** Run `deploy/windows/install-backup-task.ps1` with `-ProjectRoot`, an off-host UNC `-BackupDirectory`, and a dedicated `-ServiceAccount`. The installer prompts for task credentials and schedules a daily `02:00` run via `deploy/windows/run-backup.ps1`.
- Run the scheduled task once, verify the archive appears on the destination, and complete an isolated restore drill on a regular cadence.

## Production deployment checklist

- Set `WIR_ENVIRONMENT=production`, `WIR_DEBUG=false`, strong unique `WIR_SESSION_SECRET` and `WIR_ASSOCIATE_ID_SECRET` (≥ 32 bytes), dedicated `WIR_AADHAAR_ENCRYPTION_KEY` and `WIR_QR_ENCRYPTION_KEY`, `WIR_COOKIE_SECURE=true`, and `WIR_ALLOWED_HOSTS`.
- Configure `WIR_CSRF_TRUSTED_ORIGINS` (`https://…` origins) only if cross-origin access is needed; leave empty for same-origin deployments.
- Back up the database, run `python -m backend.migrations.cli upgrade`, and verify `python -m backend.migrations.cli check`.
- Run `python manage.py collectstatic --noinput` and serve `staticfiles/` directly from the reverse proxy (see `deploy/nginx/workforce360.conf.example`).
- Run Waitress with `python -m backend.server --host 127.0.0.1 --port 8000 --threads 8` (see `deploy/systemd/workforce360.service`). Do not expose Django's development server or Waitress directly to the network.
- Terminate TLS at the reverse proxy, preserve `Host`, set `X-Forwarded-Proto`, and enable `WIR_SECURE_PROXY_SSL_HEADER=true` only behind a proxy that strips client-supplied forwarded headers.
- Keep `data/` and uploaded photos on persistent storage restricted to the application service account, and store `.env` in a separate secrets manager.
- Configure scheduled off-host backups, verify an isolated restore drill, route structured JSON stdout logs to your log collector, and monitor `GET /api/health`.
- Verify production security settings and the live HTTPS deployment:

```sh
python manage.py check --deploy
python scripts/verify_deployment.py --http-url http://<host> --https-url https://<host>
```

## Known production-hardening limitations

- Alembic revisions `0002`–`0005` have reversible downgrades, while the legacy adoption baseline (`0001`) intentionally rolls back by restoring its verified pre-upgrade backup rather than dropping legacy tables/columns.
- Backup verification, retention, isolated restore, and Linux/Windows scheduling templates are included, but the target host must supply the restricted off-host destination, ACLs/encryption, service credentials, and operational restore drills.
- Playwright browser tests cover admin login, contact search, active visitor filtering, role-specific navigation, and Waitress `/api/health`; broader manual verification across physical cameras, hardware QR scanners, and site-specific datasets remains needed.
- Synthetic benchmarks validate the listing and SQL-ranked gate-presence indexes, but SQLite remains single-writer (`BEGIN IMMEDIATE`); capacity and concurrency under the target production workload should be measured before deployment.
- Nginx/Waitress templates and `scripts/verify_deployment.py` are provided, while real DNS, TLS certificates, external monitoring, and alert delivery must be verified in the target environment.

## Troubleshooting

### Virtual-environment mismatch

All project commands must run with the virtual-environment Python. Symptoms of using the wrong interpreter include `ModuleNotFoundError` for packages that are installed:

```powershell
# WRONG — uses system Python:
python -m backend.create_admin

# CORRECT — uses the project venv:
.\.venv\Scripts\python.exe -m backend.create_admin
# OR activate the venv first:
.\.venv\Scripts\Activate.ps1
python -m backend.create_admin
```

`backend.create_admin` attempts to re-launch itself with `.venv` when run from another interpreter, but always prefer activating or calling the venv Python directly.

### Dependency issues

If imports fail after a `pip` upgrade or reinstall, pin all packages back to known-good versions:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If a package has a corrupted `RECORD` file (e.g., `Cannot uninstall ... no RECORD file was found`), force-install that package:

```powershell
.\.venv\Scripts\python.exe -m pip install --ignore-installed --no-deps <package>==<version>
```

### Database migration errors

If startup fails with a migration error in production, back up the database, run `python -m backend.migrations.cli upgrade`, and confirm `python -m backend.migrations.cli check` reports `head`. Never reset or delete `data/wir.sqlite3` on an existing installation.
