"""LinkGuard's memory between scans (SQLite).

Three things are kept so that repeat scans of a large repository are cheap and so that link health can be
followed over time:

  documents   - links already extracted from a file, keyed by path + size + modified time.
                An unchanged file is never opened again.
  checks      - the latest check result for every URL. A result younger than `max_age_hours` is reused
                instead of fetching the URL again (temporary failures are always re-checked).
  history     - one row per URL per scan (label + time), so a report can say "broken since 3 March"
                and a scheduled scan can list only links that broke since the last one.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    path   TEXT PRIMARY KEY,
    size   INTEGER NOT NULL,
    mtime  INTEGER NOT NULL,
    data   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
    key        TEXT PRIMARY KEY,
    checked_at REAL NOT NULL,
    label      TEXT NOT NULL,
    data       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    key        TEXT NOT NULL,
    run_id     TEXT NOT NULL,
    checked_at REAL NOT NULL,
    label      TEXT NOT NULL,
    grp        TEXT NOT NULL,
    PRIMARY KEY (key, run_id)
);
CREATE INDEX IF NOT EXISTS ix_hist_key ON history(key, checked_at);
CREATE TABLE IF NOT EXISTS remedies (
    key        TEXT PRIMARY KEY,
    label      TEXT NOT NULL,
    found_at   REAL NOT NULL,
    data       TEXT NOT NULL
);
"""

# results that may change minute to minute: always fetch again
# Results that say more about the moment than about the link: never reused, always checked again next scan.
# DNS_FAILURE is here because a dropped connection or a flaky resolver looks exactly like a dead domain.
VOLATILE = {"TIMEOUT", "CONNECTION_FAILURE", "DNS_FAILURE", "SERVER_ERROR", "BLOCKED", "NOT_CHECKED", "OFFLINE"}


class LinkDB:
    def __init__(self, path: Path | str, max_age_hours: float = 24.0):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_age = max_age_hours * 3600
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)

    # ------------------------------------------------------------ documents
    def get_doc(self, path: str, size: int, mtime: int) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT data FROM documents WHERE path=? AND size=? AND mtime=?",
                                   (path, size, mtime)).fetchone()
        return json.loads(row[0]) if row else None

    def put_doc(self, path: str, size: int, mtime: int, data: dict):
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO documents(path, size, mtime, data) VALUES (?,?,?,?)",
                             (path, size, mtime, json.dumps(data)))
            self._db.commit()

    # ------------------------------------------------------------ checks
    def get_check(self, key: str, max_age: float | None = None) -> dict | None:
        """The last answer for this URL, unless it is older than max_age seconds (default: the setting)."""
        max_age = self.max_age if max_age is None else max_age
        if max_age <= 0:
            return None
        with self._lock:
            row = self._db.execute("SELECT checked_at, label, data FROM checks WHERE key=?", (key,)).fetchone()
        if not row or row[1] in VOLATILE or time.time() - row[0] > max_age:
            return None
        d = json.loads(row[2])
        d["cached_at"] = row[0]
        return d

    def put_check(self, key: str, result: dict):
        data = {k: v for k, v in result.items() if k != "cached_at"}
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO checks(key, checked_at, label, data) VALUES (?,?,?,?)",
                             (key, time.time(), result.get("label", ""), json.dumps(data, default=str)))
            self._db.commit()

    # ------------------------------------------------------------ remedies
    def get_remedy(self, key: str, label: str, max_age: float | None = None) -> list | None:
        """Candidates found for this link in an earlier scan, if the link is still broken the same way."""
        max_age = self.max_age if max_age is None else max_age
        if max_age <= 0:
            return None
        with self._lock:
            row = self._db.execute("SELECT label, found_at, data FROM remedies WHERE key=?", (key,)).fetchone()
        if not row or row[0] != label or time.time() - row[1] > max_age:
            return None
        return json.loads(row[2])

    def put_remedy(self, key: str, label: str, candidates: list):
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO remedies(key, label, found_at, data) VALUES (?,?,?,?)",
                             (key, label, time.time(), json.dumps(candidates, default=str)))
            self._db.commit()

    # ------------------------------------------------------------ history
    def record(self, run_id: str, results: dict[str, dict]):
        now = time.time()
        with self._lock:
            self._db.executemany(
                "INSERT OR REPLACE INTO history(key, run_id, checked_at, label, grp) VALUES (?,?,?,?,?)",
                [(k, run_id, now, r.get("label", ""), r.get("group", "")) for k, r in results.items()
                 if r.get("label") != "OFFLINE"])   # "we had no internet" says nothing about the link
            self._db.commit()

    def broken_since(self, key: str) -> float | None:
        """Time of the first scan in the current unbroken run of 'not ok' results, or None if the link is ok."""
        with self._lock:
            rows = self._db.execute("SELECT checked_at, grp FROM history WHERE key=? ORDER BY checked_at DESC",
                                    (key,)).fetchall()
        since = None
        for t, g in rows:
            if g in ("ok", "unknown"):
                break
            since = t
        return since

    def previous_group(self, key: str, run_id: str) -> str | None:
        """Group the link had in the scan before `run_id` (None if never seen)."""
        with self._lock:
            row = self._db.execute(
                "SELECT grp FROM history WHERE key=? AND run_id<>? ORDER BY checked_at DESC LIMIT 1",
                (key, run_id)).fetchone()
        return row[0] if row else None

    def stats(self) -> dict:
        with self._lock:
            docs = self._db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            urls = self._db.execute("SELECT COUNT(*) FROM checks").fetchone()[0]
            scans = self._db.execute("SELECT COUNT(DISTINCT run_id) FROM history").fetchone()[0]
        return {"documents": docs, "urls": urls, "scans": scans}
