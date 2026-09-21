"""SQLite job history + duplicate detection. Plain sqlite3, no ORM."""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    status TEXT NOT NULL,
    output TEXT,
    detail TEXT,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint ON jobs(fingerprint);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
"""


@dataclass
class Job:
    id: int
    source: str
    fingerprint: str
    status: str
    output: str | None
    detail: str | None
    created: float
    updated: float


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    return conn


def record(conn: sqlite3.Connection, *, source: str, fingerprint: str,
           status: str, output: str | None = None,
           detail: dict | None = None) -> int:
    now = time.time()
    cur = conn.execute(
        "INSERT INTO jobs (source, fingerprint, status, output, detail, created, updated)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (source, fingerprint, status, output,
         json.dumps(detail) if detail else None, now, now),
    )
    conn.commit()
    return int(cur.lastrowid)


def completed_for(conn: sqlite3.Connection, fingerprint: str) -> Job | None:
    cur = conn.execute(
        "SELECT id, source, fingerprint, status, output, detail, created, updated"
        " FROM jobs WHERE fingerprint = ? AND status = 'done'"
        " ORDER BY id DESC LIMIT 1",
        (fingerprint,),
    )
    row = cur.fetchone()
    return Job(*row) if row else None


def recent(conn: sqlite3.Connection, limit: int = 20) -> list[Job]:
    cur = conn.execute(
        "SELECT id, source, fingerprint, status, output, detail, created, updated"
        " FROM jobs ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    return [Job(*r) for r in cur.fetchall()]


def get(conn: sqlite3.Connection, job_id: int) -> Job | None:
    cur = conn.execute(
        "SELECT id, source, fingerprint, status, output, detail, created, updated"
        " FROM jobs WHERE id = ?",
        (job_id,),
    )
    row = cur.fetchone()
    return Job(*row) if row else None


def mark_failed(conn: sqlite3.Connection, job_id: int, detail: dict) -> None:
    conn.execute(
        "UPDATE jobs SET status = 'failed', detail = ?, updated = ? WHERE id = ?",
        (json.dumps(detail), time.time(), job_id),
    )
    conn.commit()
