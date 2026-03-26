"""
SQLite persistence layer for PPAS.

Tables
------
task_runs
    One row per task execution.  Tracks status, points earned, and any error.

Schema is created automatically on first use via :func:`init_db`.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Generator, List, Optional

from src.core.logger import get_logger

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Data classes (returned by query methods – no ORM dependency for callers)
# ---------------------------------------------------------------------------

@dataclass
class TaskRun:
    """Represents one row in ``task_runs``."""

    id: int
    task_name: str
    site: str
    status: str          # "success" | "failure" | "skipped"
    points_earned: int
    started_at: datetime
    finished_at: Optional[datetime]
    error_message: Optional[str]


@dataclass
class DailySummary:
    """Aggregated stats for a single calendar day."""

    day: date
    total_points: int
    success_count: int
    failure_count: int
    skipped_count: int


# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------

_CREATE_TASK_RUNS = """
CREATE TABLE IF NOT EXISTS task_runs (
    id             INTEGER  PRIMARY KEY AUTOINCREMENT,
    task_name      TEXT     NOT NULL,
    site           TEXT     NOT NULL,
    status         TEXT     NOT NULL CHECK(status IN ('success', 'failure', 'skipped')),
    points_earned  INTEGER  NOT NULL DEFAULT 0,
    started_at     TEXT     NOT NULL,
    finished_at    TEXT,
    error_message  TEXT
);
"""

_CREATE_IDX_STARTED = """
CREATE INDEX IF NOT EXISTS idx_task_runs_started_at ON task_runs (started_at);
"""


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------

class DBManager:
    """Thin wrapper around :mod:`sqlite3` for PPAS persistence.

    Args:
        db_path: Filesystem path to the SQLite database file.
                 The parent directory must exist.
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._init_db()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        """Yield a connection with row_factory set to :class:`sqlite3.Row`."""
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")   # safer for concurrent reads
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        """Create tables and indexes if they do not exist."""
        with self._connect() as conn:
            conn.execute(_CREATE_TASK_RUNS)
            conn.execute(_CREATE_IDX_STARTED)
        logger.debug("Database initialised at %s", self._db_path)

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def record_run(
        self,
        *,
        task_name: str,
        site: str,
        status: str,
        points_earned: int = 0,
        started_at: datetime,
        finished_at: Optional[datetime] = None,
        error_message: Optional[str] = None,
    ) -> int:
        """Insert one task execution record and return its ``id``.

        Args:
            task_name:     Short identifier for the task (e.g. ``"lucky_kuji"``).
            site:          Target site name (e.g. ``"rakuten"``).
            status:        One of ``"success"``, ``"failure"``, or ``"skipped"``.
            points_earned: Points awarded during this run (0 if none / unknown).
            started_at:    When the task started.
            finished_at:   When the task finished (``None`` if still running).
            error_message: Exception message on failure.

        Returns:
            The auto-assigned ``id`` of the inserted row.
        """
        sql = """
            INSERT INTO task_runs
                (task_name, site, status, points_earned, started_at, finished_at, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """
        with self._connect() as conn:
            cur = conn.execute(
                sql,
                (
                    task_name,
                    site,
                    status,
                    points_earned,
                    started_at.isoformat(),
                    finished_at.isoformat() if finished_at else None,
                    error_message,
                ),
            )
            row_id: int = cur.lastrowid  # type: ignore[assignment]

        logger.debug("Recorded run id=%d task=%s status=%s points=%d", row_id, task_name, status, points_earned)
        return row_id

    def update_run(
        self,
        run_id: int,
        *,
        status: str,
        points_earned: int = 0,
        finished_at: Optional[datetime] = None,
        error_message: Optional[str] = None,
    ) -> None:
        """Update an existing run row (call after a task completes).

        Args:
            run_id:        Row id returned by :meth:`record_run`.
            status:        Final status.
            points_earned: Final points total.
            finished_at:   Completion timestamp.
            error_message: Error detail on failure.
        """
        sql = """
            UPDATE task_runs
            SET status = ?, points_earned = ?, finished_at = ?, error_message = ?
            WHERE id = ?
        """
        with self._connect() as conn:
            conn.execute(
                sql,
                (
                    status,
                    points_earned,
                    finished_at.isoformat() if finished_at else None,
                    error_message,
                    run_id,
                ),
            )
        logger.debug("Updated run id=%d status=%s points=%d", run_id, status, points_earned)

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get_recent_runs(self, limit: int = 50) -> List[TaskRun]:
        """Return the most recent *limit* task runs, newest first.

        Args:
            limit: Maximum number of rows to return.

        Returns:
            List of :class:`TaskRun` instances.
        """
        sql = """
            SELECT id, task_name, site, status, points_earned,
                   started_at, finished_at, error_message
            FROM task_runs
            ORDER BY started_at DESC
            LIMIT ?
        """
        with self._connect() as conn:
            rows = conn.execute(sql, (limit,)).fetchall()

        return [_row_to_task_run(r) for r in rows]

    def get_daily_summary(self, target_date: Optional[date] = None) -> DailySummary:
        """Return aggregated stats for *target_date* (defaults to today).

        Args:
            target_date: The calendar day to aggregate.  Defaults to today
                         (``datetime.utcnow().date()``).

        Returns:
            A :class:`DailySummary` with point totals and run counts.
        """
        if target_date is None:
            target_date = datetime.utcnow().date()

        day_str = target_date.isoformat()  # "YYYY-MM-DD"

        sql = """
            SELECT
                COALESCE(SUM(points_earned), 0)                          AS total_points,
                COALESCE(SUM(status = 'success'),  0)                    AS success_count,
                COALESCE(SUM(status = 'failure'),  0)                    AS failure_count,
                COALESCE(SUM(status = 'skipped'),  0)                    AS skipped_count
            FROM task_runs
            WHERE DATE(started_at) = ?
        """
        with self._connect() as conn:
            row = conn.execute(sql, (day_str,)).fetchone()

        return DailySummary(
            day=target_date,
            total_points=row["total_points"],
            success_count=row["success_count"],
            failure_count=row["failure_count"],
            skipped_count=row["skipped_count"],
        )

    def get_summary_range(self, start: date, end: date) -> List[DailySummary]:
        """Return daily summaries for each day in ``[start, end]``.

        Args:
            start: First day (inclusive).
            end:   Last day (inclusive).

        Returns:
            List of :class:`DailySummary`, one per day that has records.
        """
        sql = """
            SELECT
                DATE(started_at)                                         AS day,
                COALESCE(SUM(points_earned), 0)                          AS total_points,
                COALESCE(SUM(status = 'success'),  0)                    AS success_count,
                COALESCE(SUM(status = 'failure'),  0)                    AS failure_count,
                COALESCE(SUM(status = 'skipped'),  0)                    AS skipped_count
            FROM task_runs
            WHERE DATE(started_at) BETWEEN ? AND ?
            GROUP BY DATE(started_at)
            ORDER BY day ASC
        """
        with self._connect() as conn:
            rows = conn.execute(sql, (start.isoformat(), end.isoformat())).fetchall()

        return [
            DailySummary(
                day=date.fromisoformat(r["day"]),
                total_points=r["total_points"],
                success_count=r["success_count"],
                failure_count=r["failure_count"],
                skipped_count=r["skipped_count"],
            )
            for r in rows
        ]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _row_to_task_run(row: sqlite3.Row) -> TaskRun:
    return TaskRun(
        id=row["id"],
        task_name=row["task_name"],
        site=row["site"],
        status=row["status"],
        points_earned=row["points_earned"],
        started_at=datetime.fromisoformat(row["started_at"]),
        finished_at=datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None,
        error_message=row["error_message"],
    )
