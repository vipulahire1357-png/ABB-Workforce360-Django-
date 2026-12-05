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
- Record accepted and rejected gate scans. Accepted scans follow the daily entry and exit rules implemented by the gate service.
- Manual exit support for associates (after 22:00 IST) and visitors (after 20:00 IST).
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

Set `WIR_AADHAAR_ENCRYPTION_KEY` to a Fernet key before registering records that contain Aadhaar data. Generate one with:

```sh
# Windows PowerShell
.\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

# macOS or Linux
.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep the original encryption key for an existing database. Without a valid key, Aadhaar registration is unavailable.

The configuration uses:

- `WIR_DATABASE_URL`: SQLite at `data/wir.sqlite3`
- `WIR_UPLOAD_DIR`: associate photo storage (default: `./data/uploads/associates`)
- `WIR_VISITOR_UPLOAD_DIR`: visitor photo storage
- `WIR_LOGO_PATH`: Workforce360 logo used by generated cards
- `WIR_SITE_TIMEZONE`: site timezone; defaults to `Asia/Kolkata`
- `WIR_COOKIE_SECURE`: enable secure cookies when HTTPS is configured

Paths can be relative to the repository root or absolute. Keep the database and uploads in persistent storage. Never commit `.env`, `secrets.md`, database files, or real photos.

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
| `ADMIN` | Dashboard, associates, visitors, gate operations and reports, canteen operations and transactions |
| `GATE` | Associate lookup, visitor management, gate operations and gate reports |
| `CANTEEN` | Associate lookup, canteen operations and canteen transactions |

State-changing requests use Django CSRF protection. Passwords are stored as Argon2 hashes. Aadhaar values are encrypted at rest when the encryption key is configured and are masked in list responses.

## API overview

All paths are relative to the local server root. Protected routes require an authenticated session and the listed role.

| Route | Purpose | Roles |
| --- | --- | --- |
| `GET /api/health` | Database health check | Public |
| `POST /api/auth/login` | Start an operator session | Public |
| `GET /api/auth/me`, `POST /api/auth/logout` | Read or end the session | Signed-in |
| `GET /api/summary` | Associate counts | All roles |
| `GET/POST /api/associates` | Search/list or register associates | All roles |
| `GET /api/associates/search`, `GET /api/associates/{id}` | Associate lookup and details | All roles |
| `PATCH /api/associates/{id}/status` | Update associate status | All roles |
| `GET /api/associates/{id}/photo`, `GET /api/associates/{id}/id-card` | Associate photo or PDF card | All roles |
| `POST /api/gate/scan`, `GET /api/gate/transactions`, `GET /api/gate/report` | Gate scans and reports | `ADMIN`, `GATE` |
| `POST /api/gate/manual-exit` | Manual exit (time-restricted) | `ADMIN`, `GATE` |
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
| `/api/workers/{id}/photo` | `/api/associates/{id}/photo` |
| `/api/workers/{id}/id-card` | `/api/associates/{id}/id-card` |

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

The default database is `data/wir.sqlite3`; uploaded associate and visitor photos are stored under `data/uploads/`. Stop the application before copying the SQLite database and photo folders. Back up `.env` securely alongside the data because its secrets are required to preserve existing associate IDs and decrypt stored Aadhaar values. Do not reset or delete the existing database as a setup step.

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

On startup, the application automatically:
- Creates missing tables (`workers`, `gate_transactions`, `canteen_transactions`, `visitors`, `sequences`, `admins`)
- Adds missing columns (`remark`, `meal_type`, `person_name`, `qr_code`)
- Migrates `person_type` values from `WORKER` to `ASSOCIATE`
- Renames sequences from legacy names

No manual migration steps are required. Keep a backup of `data/wir.sqlite3` before major upgrades.

## Production checklist

- [ ] Set `DEBUG = False` in `workforce360/settings.py`
- [ ] Add your domain to `ALLOWED_HOSTS` in `workforce360/settings.py`
- [ ] Set `WIR_COOKIE_SECURE=true` in `.env` (requires HTTPS)
- [ ] Generate strong unique values (≥32 bytes) for `WIR_SESSION_SECRET` and `WIR_ASSOCIATE_ID_SECRET`
- [ ] Generate and set a Fernet key for `WIR_AADHAAR_ENCRYPTION_KEY`
- [ ] Serve with Gunicorn/Waitress behind Nginx or Apache with TLS
- [ ] Set up regular backups of `data/wir.sqlite3`, `data/uploads/`, and `.env`
- [ ] Restrict file permissions on `.env` and `secrets.md`
- [ ] Review and update operator passwords to production-strength values

## Known limits

- SQLite is single-writer; high-concurrency deployments should consider PostgreSQL
- Django `DEBUG` is enabled by default (development mode) — disable for production
- The custom `runserver` command rejects non-loopback bind addresses; use a WSGI server for network access
- No Docker or container setup is provided — deploy natively or create your own Dockerfile
