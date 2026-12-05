"""Measure representative paginated chronology queries on synthetic SQLite data."""

from __future__ import annotations

import sqlite3
import statistics
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROWS = 100_000
PAGE = 100
QUERY = "SELECT id, scan_timestamp FROM gate_transactions WHERE event_date = ? ORDER BY scan_timestamp DESC, id DESC LIMIT ? OFFSET ?"


def measure(connection: sqlite3.Connection, day: str) -> tuple[float, list[str]]:
    timings = []
    for _ in range(9):
        started = time.perf_counter()
        connection.execute(QUERY, (day, PAGE, 0)).fetchall()
        timings.append((time.perf_counter() - started) * 1000)
    plan = [row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + QUERY, (day, PAGE, 0))]
    return statistics.median(timings), plan


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="workforce360-query-benchmark-") as folder:
        database = Path(folder) / "benchmark.sqlite3"
        connection = sqlite3.connect(database)
        connection.execute(
            "CREATE TABLE gate_transactions (id INTEGER PRIMARY KEY, event_date TEXT NOT NULL, scan_timestamp TEXT NOT NULL)"
        )
        day = date(2026, 12, 1)
        start = datetime(2026, 12, 1)
        connection.executemany(
            "INSERT INTO gate_transactions (event_date, scan_timestamp) VALUES (?, ?)",
            ((day.isoformat(), (start + timedelta(seconds=index)).isoformat()) for index in range(ROWS)),
        )
        connection.commit()
        before_ms, before_plan = measure(connection, day.isoformat())
        connection.execute("CREATE INDEX ix_gate_event_scan_id ON gate_transactions(event_date, scan_timestamp, id)")
        connection.commit()
        after_ms, after_plan = measure(connection, day.isoformat())
        print(f"Synthetic rows: {ROWS:,}; page size: {PAGE}")
        print(f"Median query before index: {before_ms:.3f} ms")
        print(f"Median query after index:  {after_ms:.3f} ms")
        print(f"Before plan: {before_plan}")
        print(f"After plan:  {after_plan}")
        connection.close()


if __name__ == "__main__":
    main()
