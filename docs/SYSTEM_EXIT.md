# System Exit and Gate Business Day

Gate records use `WIR_SITE_TIMEZONE` (default `Asia/Kolkata`) and a business day that begins at `WIR_SYSTEM_EXIT_HOUR` (default 03:00). Times from 03:00 through 02:59:59 belong to one business day. An accepted EXIT after midnight closes the preceding evening's accepted ENTRY.

At the close of each ended business day, System Exit writes an accepted EXIT for every associate or visitor whose latest accepted event is an ENTRY. The new row retains the ENTRY's business date, uses the configured close instant as its timestamp, and stores `System Exit` as its remark. It does not change person status or remove history. Inactive associates and expired/inactive visitor passes are also closed. Repeated and concurrent runs are idempotent and serialized using SQLite's immediate write transaction. No schema migration is needed.

## Scheduling

The application does not start an in-process scheduler. This avoids duplicate background loops caused by Django autoreload or multiple web-server processes. The supported Windows deployment uses Task Scheduler:

1. Back up the live database and verify the backup.
2. Run `python manage.py run_system_exit --dry-run`; review the count carefully. The first run can include historical open entries.
3. After reviewing the count, run `python manage.py run_system_exit` once to explicitly close those entries.
4. Register the daily task at 03:05:

   ```powershell
   .\deploy\windows\install-system-exit-task.ps1 -ProjectRoot (Get-Location).Path -ServiceAccount 'COMPUTER\workforce360'
   ```

   The installer prompts for the Windows service-account password. The task uses Windows' Start When Available setting, ignores overlapping instances, and writes output to `data\logs\system-exit.log`.
5. Run the task once from Task Scheduler and verify Last Run Result and the log. Keep external monitoring or an operational check on the task enabled state and result.

If the machine or application was unavailable at 03:05, Task Scheduler runs the command when available. For manual recovery, use the same dry-run review followed by `python manage.py run_system_exit`. The command catches up all ended business days, so retries do not duplicate rows.

`WIR_SYSTEM_EXIT_ENABLED=false` disables automatic System Exit runs. The command is safe to schedule only when this is `true`.

## Management command

```powershell
.\.venv\Scripts\python.exe manage.py run_system_exit --dry-run
.\.venv\Scripts\python.exe manage.py run_system_exit
```

## Manual Exit and people inside

`GET /api/gate/inside` is available to `ADMIN` and `GATE` roles. It returns each person's latest accepted state, name, photo URL, public ID and number, type, status, entry timestamp, and manual-exit availability. Old open entries are marked pending and cannot be manually exited until the scheduled System Exit closes them. It does not itself run historical cleanup.

The Gate Scanner dialog provides search and Associate/Visitor filtering, displays the above details, and requires confirmation before a manual EXIT. The existing ID / USB scanner entry remains supported. The API continues to validate identity, active status, open entry, and cutoff on the server and writes the EXIT atomically.

Manual exit cutoffs default to 22:00 for associates and 20:00 for visitors, and remain open until System Exit. Set `WIR_MANUAL_EXIT_ASSOCIATE_HOUR`, `WIR_MANUAL_EXIT_VISITOR_HOUR`, `WIR_SYSTEM_EXIT_HOUR`, `WIR_SYSTEM_EXIT_ENABLED`, and `WIR_SITE_TIMEZONE` in the service environment to change policy. Startup validates the hours and timezone.
