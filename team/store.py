"""One SQLite file (workspace/team.db) for everything the team features remember."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    email         TEXT NOT NULL UNIQUE,              -- lower case
    name          TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('viewer', 'reviewer', 'admin')),
    password      TEXT NOT NULL DEFAULT '',          -- scrypt hash; '' until the invite link is used
    disabled      INTEGER NOT NULL DEFAULT 0,
    created_at    REAL NOT NULL,
    last_login_at REAL
);
CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,                     -- SHA-256 of the cookie, never the cookie itself
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    seen_at    REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS links (                   -- one-time "choose a password" links
    token      TEXT PRIMARY KEY,                     -- SHA-256 of the token in the link
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose    TEXT NOT NULL,                        -- invite / reset
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (                -- failed sign-ins and other things that must be slowed down
    kind TEXT NOT NULL,
    who  TEXT NOT NULL,
    ip   TEXT NOT NULL,
    at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_attempts ON attempts(kind, at);
CREATE TABLE IF NOT EXISTS activity (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      REAL NOT NULL,
    user_id INTEGER,
    who     TEXT NOT NULL,                           -- kept as text, so it survives the account
    action  TEXT NOT NULL,
    text    TEXT NOT NULL,
    run_id  TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL                              -- JSON
);
CREATE TABLE IF NOT EXISTS connections (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    type         TEXT NOT NULL,                      -- sharepoint / gdrive
    name         TEXT NOT NULL,
    allow_write  INTEGER NOT NULL DEFAULT 0,
    settings     TEXT NOT NULL,                      -- JSON, nothing secret
    secret       TEXT NOT NULL,                      -- encrypted (vault.py)
    created_at   REAL NOT NULL,
    last_sync_at REAL,
    files        INTEGER NOT NULL DEFAULT 0,
    error        TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS library_files (           -- what the local copy of a connected library holds
    connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
    item_id       TEXT NOT NULL,
    rel_path      TEXT NOT NULL,                     -- in the local copy
    remote_path   TEXT NOT NULL,                     -- as people see it
    web_url       TEXT NOT NULL DEFAULT '',
    version       TEXT NOT NULL,                     -- eTag / revision the local copy was made from
    native        TEXT NOT NULL DEFAULT '',          -- document / spreadsheet / presentation for Google's own formats
    size          INTEGER NOT NULL DEFAULT 0,
    skipped       TEXT NOT NULL DEFAULT '',          -- why it was not downloaded ('' = it was)
    sha256        TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (connection_id, item_id)
);
CREATE INDEX IF NOT EXISTS ix_library_rel ON library_files(connection_id, rel_path);
CREATE TABLE IF NOT EXISTS schedules (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    enabled      INTEGER NOT NULL DEFAULT 1,
    source       TEXT NOT NULL,                      -- JSON {"type": "folder", "folder"} / {"type": "connection", ...}
    repeat       TEXT NOT NULL,                      -- hourly / daily / weekly / monthly
    time         TEXT NOT NULL,                      -- HH:MM
    weekdays     TEXT NOT NULL,                      -- JSON list, 0 = Monday
    month_day    INTEGER NOT NULL,
    timezone     TEXT NOT NULL,
    private      INTEGER NOT NULL DEFAULT 0,
    alert        TEXT NOT NULL,                      -- new / problems / always / never
    recipients   TEXT NOT NULL,                      -- JSON list
    created_by   TEXT NOT NULL,
    created_at   REAL NOT NULL,
    next_run_at  REAL
);
CREATE TABLE IF NOT EXISTS schedule_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    schedule_id INTEGER NOT NULL REFERENCES schedules(id) ON DELETE CASCADE,
    run_id      TEXT NOT NULL DEFAULT '',
    started_at  REAL NOT NULL,
    finished_at REAL,
    status      TEXT NOT NULL,                       -- running / ok / failed
    error       TEXT NOT NULL DEFAULT '',
    documents   INTEGER NOT NULL DEFAULT 0,
    new         INTEGER NOT NULL DEFAULT 0,
    still       INTEGER NOT NULL DEFAULT 0,
    fixed       INTEGER NOT NULL DEFAULT 0,
    email       TEXT NOT NULL DEFAULT ''             -- sent / '' (nothing to send) / why it was not sent
);
CREATE INDEX IF NOT EXISTS ix_schedule_runs ON schedule_runs(schedule_id, id);
CREATE TABLE IF NOT EXISTS schedule_links (          -- links already known to be broken, per schedule
    schedule_id INTEGER NOT NULL REFERENCES schedules(id) ON DELETE CASCADE,
    key         TEXT NOT NULL,
    since       REAL NOT NULL,
    places      TEXT NOT NULL,                       -- JSON list of documents it was last seen in
    PRIMARY KEY (schedule_id, key)
);
CREATE TABLE IF NOT EXISTS outbox (                  -- emails about scheduled scans that still have to be sent
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    schedule_run_id INTEGER NOT NULL REFERENCES schedule_runs(id) ON DELETE CASCADE,
    recipients      TEXT NOT NULL,                   -- JSON list
    subject         TEXT NOT NULL,
    text            TEXT NOT NULL,
    html            TEXT NOT NULL,
    tries           INTEGER NOT NULL DEFAULT 0,
    next_try_at     REAL NOT NULL
);
"""


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        # other accounts on the same computer have no business in here (Windows goes by the folder's own permissions)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None, timeout=10)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)

    def close(self):
        with self._lock:
            self._db.close()

    # ------------------------------------------------------------ queries
    def all(self, sql: str, *args) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def one(self, sql: str, *args) -> dict | None:
        with self._lock:
            r = self._db.execute(sql, args).fetchone()
        return dict(r) if r else None

    def run(self, sql: str, *args) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, args)

    def many(self, sql: str, rows: list[tuple]):
        """The same statement for many rows, a thousand at a time so that others get their turn in between."""
        for i in range(0, len(rows), 1000):
            with self.tx():
                self._db.executemany(sql, rows[i:i + 1000])

    @contextmanager
    def tx(self):
        """All statements inside happen together or not at all, also when the command line tool is running too."""
        with self._lock:
            if self._db.in_transaction:      # already inside one
                yield self
                return
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    # ------------------------------------------------------------ settings
    def get_setting(self, key: str, default=None):
        r = self.one("SELECT value FROM settings WHERE key=?", key)
        return json.loads(r["value"]) if r else default

    def set_setting(self, key: str, value):
        self.run("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", key, json.dumps(value))

    def drop_setting(self, key: str):
        self.run("DELETE FROM settings WHERE key=?", key)

    # ------------------------------------------------------------ activity log
    def log(self, who, action: str, text: str, run_id: str = ""):
        """who: an access.Identity, or a plain name for things LinkGuard does by itself."""
        self.run("INSERT INTO activity(at, user_id, who, action, text, run_id) VALUES (?,?,?,?,?,?)",
                 time.time(), getattr(who, "user_id", None), getattr(who, "name", None) or str(who), action, text, run_id)

    def activity(self, limit: int = 50, before: int = 0) -> list[dict]:
        return self.all("SELECT id, at, who, action, text, run_id FROM activity WHERE (?=0 OR id<?) ORDER BY id DESC LIMIT ?",
                        before, before, max(1, min(limit, 200)))
