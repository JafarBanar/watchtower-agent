"""SQLite persistence for check results.

Uses only the standard library. The store answers two questions the rest of
the system cares about:

* "What was the last result for this check?" — powers state-change
  detection (ok -> fail means a new incident, fail -> ok means recovery).
* "What happened recently?" — feeds the evidence bundle handed to the
  analyzer, and the ``report`` command's statistics.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional

from .models import CheckResult

_SCHEMA = """
CREATE TABLE IF NOT EXISTS results (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    check_name  TEXT    NOT NULL,
    timestamp   TEXT    NOT NULL,
    ok          INTEGER NOT NULL,
    status_code INTEGER,
    latency_ms  REAL    NOT NULL,
    error       TEXT,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_results_check_time
    ON results (check_name, timestamp DESC);
"""


class ResultStore:
    """Append-only store of check results backed by SQLite."""

    def __init__(self, path: str | Path = "watchtower.db") -> None:
        self._conn = sqlite3.connect(str(path))
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        """Close the underlying connection."""
        self._conn.close()

    def record(self, result: CheckResult) -> None:
        """Persist one result."""
        self._conn.execute(
            "INSERT INTO results "
            "(check_name, timestamp, ok, status_code, latency_ms, error, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                result.check,
                result.timestamp.isoformat(),
                1 if result.ok else 0,
                result.status_code,
                result.latency_ms,
                result.error,
                result.detail,
            ),
        )
        self._conn.commit()

    def last_result(self, check_name: str) -> Optional[CheckResult]:
        """Most recent result for *check_name*, or None if never seen."""
        row = self._conn.execute(
            "SELECT check_name, timestamp, ok, status_code, latency_ms, error, detail "
            "FROM results WHERE check_name = ? ORDER BY id DESC LIMIT 1",
            (check_name,),
        ).fetchone()
        return self._row_to_result(row) if row else None

    def recent_history(self, check_name: str, limit: int = 10) -> list[CheckResult]:
        """Up to *limit* most recent results, oldest first."""
        rows = self._conn.execute(
            "SELECT check_name, timestamp, ok, status_code, latency_ms, error, detail "
            "FROM results WHERE check_name = ? ORDER BY id DESC LIMIT ?",
            (check_name, limit),
        ).fetchall()
        return [self._row_to_result(row) for row in reversed(rows)]

    def summary(self) -> list[dict]:
        """Per-check aggregate stats for the ``report`` command.

        Returns one dict per check with: name, total runs, uptime percentage,
        average/max latency, and whether the last run was healthy.
        """
        rows = self._conn.execute(
            """
            SELECT check_name,
                   COUNT(*)                          AS total,
                   SUM(ok)                           AS ok_count,
                   AVG(latency_ms)                   AS avg_latency,
                   MAX(latency_ms)                   AS max_latency
            FROM results
            GROUP BY check_name
            ORDER BY check_name
            """
        ).fetchall()
        summary = []
        for check_name, total, ok_count, avg_latency, max_latency in rows:
            last = self.last_result(check_name)
            summary.append(
                {
                    "check": check_name,
                    "total": total,
                    "uptime_pct": 100.0 * ok_count / total,
                    "avg_latency_ms": avg_latency,
                    "max_latency_ms": max_latency,
                    "last_ok": bool(last.ok) if last else None,
                }
            )
        return summary

    @staticmethod
    def _row_to_result(row: tuple) -> CheckResult:
        check_name, timestamp, ok, status_code, latency_ms, error, detail = row
        return CheckResult(
            check=check_name,
            timestamp=datetime.fromisoformat(timestamp),
            ok=bool(ok),
            status_code=status_code,
            latency_ms=latency_ms,
            error=error,
            detail=detail,
        )
