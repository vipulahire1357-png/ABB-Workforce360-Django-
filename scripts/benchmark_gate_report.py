"""Compare the legacy Python history scan with the SQL-ranked gate report."""

from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--people", type=int, default=50_000, help="Synthetic people, each with ENTRY and EXIT records")
    args = parser.parse_args()
    if args.people < 1:
        parser.error("people must be positive")

    with tempfile.TemporaryDirectory(prefix="workforce360-gate-report-") as folder:
        root = Path(folder)
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        os.environ.update(
            {
                "DJANGO_SETTINGS_MODULE": "workforce360.settings",
                "WIR_ENVIRONMENT": "development",
                "WIR_DATABASE_URL": "sqlite://",
                "WIR_SESSION_SECRET": "gate-report-benchmark-session-secret-1234567890",
                "WIR_ASSOCIATE_ID_SECRET": "gate-report-benchmark-associate-secret-1234567890",
                "WIR_UPLOAD_DIR": str(root / "uploads" / "associates"),
                "WIR_VISITOR_UPLOAD_DIR": str(root / "uploads" / "visitors"),
            }
        )
        import django

        django.setup()

        from argon2 import PasswordHasher
        from django.test import Client
        from sqlalchemy import select, text
        from sqlalchemy.orm import Session
        from backend.db import engine
        from backend.models import Admin, GateTransaction

        with Session(engine) as db:
            db.add(
                Admin(
                    username="gate-report-benchmark",
                    password_hash=PasswordHasher().hash("Benchmark-Only-Password-123!"),
                    role="ADMIN",
                )
            )
            db.commit()

        statement = (
            "INSERT INTO gate_transactions "
            "(event_date, scan_timestamp, person_id, person_type, event_type, barcode_scanned, validation_result) "
            "VALUES (?, ?, ?, 'ASSOCIATE', ?, ?, 'ACCEPTED')"
        )
        with engine.begin() as connection:
            batch = []
            for index in range(args.people):
                person_id = f"BENCH-{index:07}"
                batch.extend(
                    [
                        ("2020-01-01", "2020-01-01 08:00:00", person_id, "ENTRY", person_id),
                        ("2020-01-01", "2020-01-01 18:00:00", person_id, "EXIT", person_id),
                    ]
                )
                if len(batch) >= 10_000:
                    connection.exec_driver_sql(statement, batch)
                    batch.clear()
            if batch:
                connection.exec_driver_sql(statement, batch)
            connection.execute(text("ANALYZE"))

        gc.collect()
        tracemalloc.start()
        started = time.perf_counter()
        with Session(engine) as db:
            events = db.scalars(
                select(GateTransaction)
                .where(
                    GateTransaction.person_type.in_(("ASSOCIATE", "VISITOR")),
                    GateTransaction.validation_result == "ACCEPTED",
                    GateTransaction.event_type.in_(("ENTRY", "EXIT")),
                )
                .order_by(GateTransaction.scan_timestamp.desc(), GateTransaction.id.desc())
            ).all()
            latest = {}
            for event in events:
                latest.setdefault((event.person_type, event.person_id), event)
            legacy_inside = sum(event.event_type == "ENTRY" for event in latest.values())
        legacy_seconds = time.perf_counter() - started
        _, legacy_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        del events, latest

        client = Client(HTTP_HOST="127.0.0.1")
        login = client.post(
            "/api/auth/login",
            data=json.dumps({"username": "gate-report-benchmark", "password": "Benchmark-Only-Password-123!"}),
            content_type="application/json",
        )
        if login.status_code != 200:
            raise RuntimeError("Could not authenticate the isolated benchmark request")

        gc.collect()
        tracemalloc.start()
        started = time.perf_counter()
        response = client.get("/api/gate/report?report_date=2026-02-03")
        report_seconds = time.perf_counter() - started
        _, report_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        if response.status_code != 200:
            raise RuntimeError(f"gate_report returned HTTP {response.status_code}")
        report = response.json()
        if report["estimated_associates_inside"] != legacy_inside:
            raise RuntimeError("Legacy and SQL-ranked presence counts do not match")

        with engine.connect() as connection:
            plan = connection.execute(
                text(
                    "EXPLAIN QUERY PLAN SELECT id, person_type, person_id, event_type, "
                    "ROW_NUMBER() OVER (PARTITION BY person_type, person_id "
                    "ORDER BY scan_timestamp DESC, id DESC) AS position "
                    "FROM gate_transactions WHERE person_type IN ('ASSOCIATE','VISITOR') "
                    "AND validation_result='ACCEPTED' AND event_type IN ('ENTRY','EXIT')"
                )
            ).all()
        print(f"Historical records: {args.people * 2:,}")
        print(f"Legacy Python scan: {legacy_seconds:.3f}s, {legacy_peak / 1024 / 1024:.2f} MiB peak Python memory")
        print(f"gate_report endpoint: {report_seconds:.3f}s, {report_peak / 1024 / 1024:.2f} MiB peak Python memory")
        print(f"Presence count: {legacy_inside}; report count: {report['estimated_associates_inside']}")
        print(f"Window query plan: {[row[3] for row in plan]}")
        engine.dispose()


if __name__ == "__main__":
    main()
