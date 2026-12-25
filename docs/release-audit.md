# Release audit

Baseline on Windows, Python 3.11, isolated temporary SQLite and uploads, synthetic configuration. The full suite returned 107 passed and 1 failed. The manual-exit test issues a secure QR without configuring a test key. No application changes preceded this run.

Confirmed findings

- The shared camera loop stops the stream on every detection before submitting. Permission acquisition is not registered until after playback, so navigation can leave a pending stream alive.
- Scanner form submissions have no shared in-flight guard. Network failures do not distinguish an unknown commit from a rejection.
- Canteen UNKNOWN records store the submitted QR as person_id. Gate already hashes versioned tokens but retains arbitrary unrecognized strings. Gate history serializes the stored QR verbatim.
- The Canteen activity Refresh button invokes the transactions loader.
- Dialogs have inconsistent dismissal and focus handling. Photo capture acquires the stream before showing a cancellable dialog and preview object URLs are replaced without revocation.
- Dashboard refresh continues after leaving the page. Concurrent loads can render out of order.

Scope reviewed

Django entry points and settings, URL dispatch, signed-cookie authentication, CSRF and role decorators, SQLAlchemy models and gate/canteen services, identity and photo services, card generators, attendance views, templates, shared JavaScript and CSS, Alembic revisions, backup/restore and System Exit tasks, tests, CI and deployment scripts. Scan endpoints acquire BEGIN IMMEDIATE and commit before responding. Gate cooldown and meal eligibility remain server authoritative. Production startup validates secrets and migration revision. Existing deployment assets include Windows task scripts and Linux systemd/nginx examples. No standalone installer, executable or packaged release archive was found in the project tree outside the virtual environment.

Release changes should preserve existing records, endpoints, keys, roles, PDF layouts and migration history. Physical devices and corporate HTTPS are unavailable for acceptance here.
