# Workforce360

Workforce360 is an enterprise workforce operations application. It manages associate records, visitor passes, gate entry and exit, canteen scans with four-meal-per-day enforcement, and identity-card PDF generation.

## System diagrams

The editable PowerPoint contains a component architecture diagram and a UML domain model. The PNG previews below are exported from those slides.

[Download the editable UML PowerPoint](docs/diagrams/Workforce360-UML.pptx)

### Application architecture

![Workforce360 application architecture](docs/diagrams/workforce360-architecture.png)

### Domain model

![Workforce360 UML domain model](docs/diagrams/workforce360-domain-model.png)

## Features

- Register and manage associates, including status changes and photo uploads.
- Generate sequential Associate IDs (`WF-A-1`, `WF-A-2`, …) and secure Unique Associate IDs via HMAC.
- Duplicate prevention: Aadhaar and contact number uniqueness enforced at database and application level.
- Register visitors and issue passes that expire at the end of the registration day in the configured site timezone.
- Visitor company name dropdown (ABB / Other with conditional custom input).
- Record accepted and rejected gate scans. Gate business days run from 03:00 to 02:59 site time so night-shift exits pair with their evening entry.
- Automatically close open gate entries with a distinct System Exit at the business-day boundary; operators can also review people inside and record eligible manual exits.
- Record canteen scans with four meals per day: Breakfast (07:00–09:00), Lunch (11:00–14:00), Supper (15:00–18:00), Dinner (19:00–21:00) IST.
- Each meal can be scanned only once per person per day; scans outside meal windows are rejected.
- View dashboard counts and filter gate and canteen transactions by date, result, and meal type.
- Generate associate and visitor identity-card PDFs with Workforce360 branding.
- Apply operator roles: `ADMIN`, `GATE`, and `CANTEEN`.
- Aadhaar numbers are encrypted at rest and never exposed in QR codes, logs, or frontend HTML.

## Architecture

The browser UI uses Django templates, CSS, and browser-native JavaScript. Django handles HTTP routes, sessions, CSRF protection, and role checks. The existing SQLAlchemy models and domain services continue to use SQLite tables for workforce data. Uploaded photos and other file assets live outside the database.

This project is designed for on-premises deployment. In development mode Django's built-in server binds to loopback only. For production, serve behind a reverse proxy such as Nginx with Gunicorn or Waitress, enable HTTPS, and set `DEBUG = False` in Django settings.

### Main directories

| Path | Purpose |
| --- | --- |
| `workforce360/` | Django settings, URL configuration, and WSGI entry point |
| `webapp/` | Django views and forms, templates, static assets, and local `runserver` command |
| `backend/models.py`, `backend/db.py` | SQLAlchemy schema and SQLite setup |
| `backend/services/` | Gate, canteen, identity, visitor, photo, timezone, and card logic |
| `assets/` | Source assets used by card generation |
| `data/` | Local database and uploaded photos; ignored by Git |
| `tests/` | Django adapter and domain-rule tests |
| `docs/diagrams/` | Editable UML PowerPoint and README preview images |

## Requirements

- Python 3.11 or newer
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

### Configure secrets and local paths

Edit `.env` before starting. Set unique random values of at least 32 bytes for:

- `WIR_SESSION_SECRET`
- `WIR_ASSOCIATE_ID_SECRET` (aliased from `WIR_WORKER_ID_SECRET` for backward compatibility)

Keep the same secret for an existing database because generated associate IDs depend on it. Visitor IDs use `WIR_VISITOR_ID_SECRET` when configured; otherwise they use the associate ID secret.

Set `WIR_AADHAAR_ENCRYPTION_KEY` to a Fernet key before registering records that contain Aadhaar data. In production, also set a separate `WIR_QR_ENCRYPTION_KEY` so issued QR tokens can be reprinted while only their SHA-256 hashes are used for scanner lookup. Generate each key independently with:

```sh
# Windows PowerShell
for 
WIR_AADHAAR_ENCRYPTION_KEY
WIR_QR_ENCRYPTION_KEY
.\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

for
WIR_SESSION_SECRET=<first random value>
WIR_ASSOCIATE_ID_SECRET=<second random value>
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"


# macOS or Linux
.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep the original encryption key for an existing database. Without a valid key, Aadhaar registration is unavailable. To rotate it, take a verified backup, configure the new primary key and put the old key in `WIR_AADHAAR_ENCRYPTION_KEY_PREVIOUS`, run `python -m backend.services.rotate_aadhaar_key`, verify success, then remove the previous key and restart. The command re-encrypts associates and visitors in bounded batches inside one transaction; any decryption or verification failure rolls back the entire rotation. Do not remove the old key before the command succeeds.
Keep both keys in the deployment secret store and back them up securely. Losing the Aadhaar key prevents duplicate verification and decryption; losing the QR key prevents reprinting active QR cards, but does not stop scanners validating their stored hashes. Replace affected Associate IDs and QR credentials if the QR encryption key is lost.

The configuration uses:

- `WIR_DATABASE_URL`: SQLite at `data/wir.sqlite3`
- `WIR_UPLOAD_DIR`: associate photo storage (default: `./data/uploads/associates`)
- `WIR_VISITOR_UPLOAD_DIR`: visitor photo storage
- `WIR_LOGO_PATH`: Workforce360 logo used by generated cards
- `WIR_SITE_TIMEZONE`: site timezone; defaults to `Asia/Kolkata`
- `WIR_COOKIE_SECURE`: enable secure cookies when HTTPS is configured
- `WIR_ENVIRONMENT`: set to `production` to require secure production configuration; defaults to `development`
- `WIR_DEBUG`: optional explicit debug toggle; production rejects `true`
- `WIR_ALLOWED_HOSTS`: comma-separated production host names (required in production)
- `WIR_CSRF_TRUSTED_ORIGINS`: comma-separated trusted origins with schemes, such as `https://workforce.example.com`
- `WIR_HSTS_SECONDS`: production HSTS lifetime; defaults to one year
- `WIR_HSTS_INCLUDE_SUBDOMAINS`: defaults to `false`; enable only after confirming all subdomains use HTTPS
- `WIR_SECURE_PROXY_SSL_HEADER`: enable only behind a trusted proxy that strips client-supplied forwarded headers
- `WIR_BACKUP_DIR`: restricted off-host/separate-volume backup destination; required by `python -m backend.backup`
- `WIR_BACKUP_RETENTION_DAYS`: age-based archive retention; defaults to 30 days

Paths can be relative to the repository root or absolute. Keep the database and uploads in persistent storage. Never commit `.env`, `secrets.md`, database files, or real photos.

Production startup fails when required secrets (including the Aadhaar and QR encryption keys), allowed hosts, secure cookies, or HTTPS settings are missing or unsafe. `DEBUG` defaults to false, and configured allowed hosts are read from `WIR_ALLOWED_HOSTS`. Secure session and CSRF cookies, SSL redirects, content-type protection, and HSTS are enabled in production. HSTS applies to subdomains only when `WIR_HSTS_INCLUDE_SUBDOMAINS=true` is explicitly confirmed. Do not enable the proxy header option unless the reverse proxy is trusted and configured accordingly.

### Create an operator account

For a new installation, create an administrator or role-specific operator:

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe -m backend.create_admin

# macOS or Linux
.venv/bin/python -m backend.create_admin
```

The command prompts for a username, role (`ADMIN`, `GATE`, or `CANTEEN`), and a password of at least 14 characters. Existing installations should keep their existing accounts and secrets.

Use the same virtual-environment Python for every project command. If this command reports a missing dependency, install the requirements into that environment with `\.venv\Scripts\python.exe -m pip install -r requirements.txt` on Windows or `.venv/bin/python -m pip install -r requirements.txt` on macOS/Linux. Installing packages into a different Python interpreter will not make them available to Workforce360.

### Start the application

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe manage.py migrate 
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

The application validates required secrets, initializes missing tables, applies additive SQLite compatibility migrations, and binds the development server to loopback.

## Role access

| Role | Main access |
| --- | --- |
| `ADMIN` | Dashboard, associate management and cards, visitors, gate operations and reports, canteen operations and transactions |
| `GATE` | Visitor management, gate operations and reports; associate scan results expose only the fields needed by that workflow |
| `CANTEEN` | Canteen operations and transactions; associate scan results expose only the fields needed by that workflow |

State-changing requests use Django CSRF protection. Passwords are stored as Argon2 hashes. Aadhaar values are encrypted at rest when the encryption key is configured and are masked in list responses.

## API overview

All paths are relative to the local server root. Protected routes require an authenticated session and the listed role.

| Route | Purpose | Roles |
| --- | --- | --- |
| `GET /api/health` | Database health check | Public |
| `POST /api/auth/login` | Start an operator session | Public |
| `GET /api/auth/me`, `POST /api/auth/logout` | Read or end the session | Signed-in |
| `GET /api/summary` | Associate counts | All roles |
| `GET/POST /api/associates` | List or register associates | `ADMIN` |
| `GET /api/associates/search`, `GET /api/associates/{id}` | Minimal associate lookup; details are role-filtered | All roles |
| `POST/PATCH /api/associates/{id}/status` | Update associate status | `ADMIN` |
| `GET /api/associates/{id}/photo` | Photo used in authorized scan/history workflows | All roles |
| `GET /api/associates/{id}/id-card` | Associate ID card containing personal information | `ADMIN` |
| `POST /api/associates/{id}/qr-credential` | Replace current Associate ID and QR credential | `ADMIN` |
| `POST /api/gate/scan`, `GET /api/gate/transactions`, `GET /api/gate/report` | Gate scans and reports | `ADMIN`, `GATE` |
| `POST /api/gate/manual-exit` | Manual exit by current Associate ID, Associate No., Visitor ID, or active QR; from 22:00 for associates and 20:00 for visitors in site time | `ADMIN`, `GATE` |
| `GET /api/gate/inside` | Latest accepted ENTRY states with identity, status, and manual-exit eligibility | `ADMIN`, `GATE` |
| `GET/POST /api/visitors`, `GET /api/visitors/{id}` | Visitor registration and lookup | `ADMIN`, `GATE` |
| `GET /api/visitors/{id}/photo`, `GET /api/visitors/{id}/id-card` | Visitor photo or PDF pass | `ADMIN`, `GATE` |
| `POST /api/canteen/scan`, `GET /api/canteen/transactions`, `GET /api/canteen/report` | Canteen scans and reports | `ADMIN`, `CANTEEN` |

### Backward-compatible aliases

The following `/api/workers/` routes are maintained as aliases for backward compatibility with existing QR codes and integrations:

| Alias | Target |
| --- | --- |
| `/api/workers` | `/api/associates` |
| `/api/workers/search` | `/api/associates/search` |
| `/api/workers/{id}` | `/api/associates/{id}` |
| `/api/workers/{id}/status` | `/api/associates/{id}/status` |

New associate cards use random versioned QR tokens. Existing printed associate cards continue to work after migration as `LEGACY` credentials. Administrators can use **Replace ID & QR** to issue a new public Associate ID and random QR credential together. This immediately retires the old ID and invalidates the previous QR. The existing Associate No. and internal associate record remain unchanged, and replacement reason and retired ID are recorded in the audit history without storing bearer tokens. Download a fresh ID card after replacement; it prints the current public Associate ID and embeds the current QR credential.
| `/api/workers/{id}/photo` | `/api/associates/{id}/photo` |
| `/api/workers/{id}/id-card` | `/api/associates/{id}/id-card` |

## Gate business day and System Exit

Gate business days start at `WIR_SYSTEM_EXIT_HOUR` (default `03:00`) in `WIR_SITE_TIMEZONE` (default `Asia/Kolkata`). An accepted entry without an accepted exit is closed at the end of its business day with an accepted EXIT marked `System Exit`. The system exit works for associates and visitors, including inactive associates and expired visitor passes; it does not change their status or delete earlier transactions. Repeated and concurrent runs are serialized and safe. No database migration is required.

Manual exits remain available by current Associate ID, Associate No., Visitor ID, or active QR credential. The default eligibility window is from `WIR_MANUAL_EXIT_ASSOCIATE_HOUR=22` for associates and `WIR_MANUAL_EXIT_VISITOR_HOUR=20` for visitors until System Exit. The Gate Scanner dialog lists current inside states and supports search and type filtering; each exit requires confirmation. Set `WIR_SYSTEM_EXIT_ENABLED=false` to turn off automatic exits. These values are validated at startup.

### Windows scheduled execution

System Exit runs as an external Windows Task Scheduler task, not a web-server thread, so development autoreload and multiple server processes cannot create competing schedulers. Before the first production run, make a verified database backup and inspect the number of open entries that would be closed:

```powershell
.\.venv\Scripts\python.exe manage.py run_system_exit --dry-run
```

Review the count (the first run may include historical open entries). Run the command once manually after reviewing it, then register the daily task for 03:05 using an account with access to the project and database:

```powershell
.\deploy\windows\install-system-exit-task.ps1 -ProjectRoot (Get-Location).Path -ServiceAccount 'COMPUTER\workforce360'
```

The installer prompts for that account's password and registers a “Start when available” task. If the computer was off at 03:05, Windows runs it when available. Check Task Scheduler's Last Run Result and `data\logs\system-exit.log` after the first run and periodically. To recover after a missed run, first run `run_system_exit --dry-run`, review the count, then run `run_system_exit`; it closes all ended business days and is safe to repeat. Keep the task enabled only when `WIR_SYSTEM_EXIT_ENABLED=true`.

For local/manual operation, run `python manage.py run_system_exit` (or the virtual-environment Python equivalent). `--dry-run` performs no writes.

## Canteen meal schedule

| Meal | Time Window (IST) |
| --- | --- |
| Breakfast | 07:00 AM – 09:00 AM |
| Lunch | 11:00 AM – 02:00 PM |
| Supper | 03:00 PM – 06:00 PM |
| Dinner | 07:00 PM – 09:00 PM |

Each meal can be scanned only once per person per day. Scans outside meal windows are rejected. A qualifying gate entry is required on the same day.

## Tests and checks

Install the test dependencies when needed:

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe -m pip install -r requirements-test.txt

# macOS or Linux
.venv/bin/python -m pip install -r requirements-test.txt
```

Run the Django checks and test suites:

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe -m pytest tests/ -q --basetemp=.pytest-work

# macOS or Linux
.venv/bin/python manage.py check
.venv/bin/python -m pytest tests/ -q --basetemp=.pytest-work
```

Tests use isolated databases and temporary files. They should not use the local workforce database.

## Data and backups

The default database is `data/wir.sqlite3`; uploaded associate and visitor photos are stored under `data/uploads/`. Set `WIR_BACKUP_DIR` to a restricted off-host mount or separate backup volume and run:

```powershell
.\.venv\Scripts\python.exe -m backend.backup
```

The utility uses SQLite's online backup API, archives associate and visitor photos, verifies per-file hashes, archive CRC, and database integrity, and prunes archives older than `WIR_BACKUP_RETENTION_DAYS` (30 days by default). POSIX archive files are owner-only. Backups contain personal data: configure the destination as a separate off-host share or volume with restricted service-account access and storage encryption. Store `.env` securely in a separate secrets store because its keys preserve generated IDs and decrypt Aadhaar. Do not reset or delete the existing database as a setup step.

For a recovery rehearsal, run `python -m backend.migrations.cli restore --archive <archive.zip> --target <new-empty-folder>`. This verifies the archive and restores into a new isolated directory without overwriting live data. Point a stopped recovery instance at the restored database and upload directories, then exercise login and the primary scan workflows. To roll back an application release, stop the service and point it to the verified pre-upgrade backup copy; never test restoration over the live database. Migration `0002` has a reversible index downgrade. Migration `0001` adopts and adds compatibility fields to a legacy schema, so the supported rollback for it is restoration from the pre-upgrade backup rather than destructive schema reversal.

Before running the first migration on a production copy, create and verify a backup. Apply upgrades explicitly with `python -m backend.migrations.cli upgrade` and verify with `python -m backend.migrations.cli check`. Production startup checks the migration revision and fails if it is behind; it does not apply migrations automatically.

### Scheduled backups

- Linux: install `deploy/systemd/workforce360-backup.service` and `workforce360-backup.timer` after changing the service account, project directory, and backup mount. Set `WIR_BACKUP_DIR` in the root-readable environment file to the mounted off-host location; enable and inspect the timer with `systemctl enable --now workforce360-backup.timer` and `systemctl list-timers`.
- Windows: run `deploy/windows/install-backup-task.ps1` with the project path, off-host UNC path, and a dedicated service account. The installer prompts for the task account credentials and schedules a daily 02:00 run. Configure restricted share ACLs and SMB/storage encryption on the backup host before enabling it.
- Run the scheduled task once, verify the archive appears on the destination, then complete a restore drill using the isolated restore command above. Repeat restore drills on a documented cadence.

## Production deployment checklist

- Set `WIR_ENVIRONMENT=production`, strong unique session/associate secrets, dedicated Aadhaar and QR Fernet keys, `WIR_COOKIE_SECURE=true`, and the correct allowed hosts.
- Set CSRF trusted origins for cross-origin deployments; keep the list empty for a same-origin deployment.
- Run `python manage.py collectstatic --noinput`; serve the resulting `staticfiles/` directory from the reverse proxy.
- Use Waitress with `python -m backend.server --host 127.0.0.1 --port 8000`, behind the supplied Nginx example. Do not expose Django's development server or Waitress directly to the internet.
- Serve behind HTTPS. The proxy must preserve the host, set `X-Forwarded-Proto` itself, and block direct access to Waitress. Set `WIR_SECURE_PROXY_SSL_HEADER=true` only with that trusted proxy configuration.
- Keep the SQLite database and uploaded photographs on persistent storage with access restricted to the application service account.
- Configure the supplied backup scheduler only after the off-host destination, service-account access, and encryption have been verified. A backup stored beside the live database does not protect against host or disk loss.
- Periodically restore a backup into an isolated environment and verify database integrity, photos, authentication, and primary scan workflows.
- Send structured stdout logs to the organization's log collector and configure external monitoring to poll `/api/health` and alert on service or scheduled-backup failures. Logs avoid passwords, Aadhaar values, and contact details.
- After DNS and certificates are active, run `python scripts/verify_deployment.py --http-url http://<host> --https-url https://<host>` from a trusted network.
- Before release, run the Django system check and test suite against an isolated test database.

## Known production-hardening limitations

- Versioned Alembic revisions now adopt existing databases and add reversible listing indexes. The legacy baseline itself is intentionally rolled back by restoring its verified pre-upgrade backup; destructive downgrade is not supported.
- Backup verification, retention, isolated restore, and Linux/Windows scheduling templates are implemented. The production host still must provide the off-host destination, ACLs/encryption, service credentials, run the schedule, and rehearse recovery.
- Playwright browser tests cover admin login, contact search, active visitor filtering, gate scan, transaction history navigation, and role-specific menus. Broader manual verification across real cameras, hardware scanners, and each organization's data remains needed.
- Lint and focused format checks are in CI. A synthetic 100,000-row query benchmark validates the new indexes, but workload-specific capacity and concurrency measurements still need the target production workload.
- Nginx/Waitress configuration and a public HTTPS verification script are provided. Real DNS, certificate, proxy, external monitoring, and alert delivery must be verified in the target environment.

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

The `create_admin` script detects this and attempts to re-launch itself with the project venv, but always prefer explicitly activating or referencing the venv Python.

### Dependency issues

If imports fail after a pip upgrade or reinstall, pin all packages back to known-good versions:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If a package has a corrupted `RECORD` file (e.g., `Cannot uninstall ... no RECORD file was found`), force-install just that package:

```powershell
.\.venv\Scripts\python.exe -m pip install --ignore-installed --no-deps <package>==<version>
```

### Database migration

For production, back up first, run `python -m backend.migrations.cli upgrade`, and confirm `python -m backend.migrations.cli check`. The app fails closed if the schema revision is outdated. For rollback of the legacy baseline, restore the verified backup to a new directory and repoint the service; do not downgrade by dropping tables or columns.

## Operational notes

- SQLite has one active writer at a time. The included benchmark is a query/index check, not a concurrency capacity test; use the target workload before choosing a database migration.
- Store `.env` and the Aadhaar encryption key in the organization's secrets manager, separate from database backups.
- The custom Django `runserver` command is development-only and is disabled in production. Use the Waitress WSGI command behind the configured reverse proxy.

Deployment steps
1. Configure a dedicated WIR_QR_ENCRYPTION_KEY in production and keep it backed up securely.
2. Back up production data, run python -m backend.migrations.cli upgrade, then python -m backend.migrations.cli check.
3. Plan a staged card reissue with site operators. Replacing an Associate ID and QR invalidates the old card immediately and downloads its replacement.
4. For Aadhaar key rotation, retain the old key temporarily in WIR_AADHAAR_ENCRYPTION_KEY_PREVIOUS, run the rotation command, verify success, then remove the previous key and restart.

























