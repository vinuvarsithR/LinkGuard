"""Local snapshot store: LinkGuard keeps its own copy of every page while the page still works.

Why: archive.org never saved a company's internal pages, and sending internal
addresses to an outside service leaks them. With this store, a later scan can
compare a replacement with *our own* copy of the original page, on our own
machine. archive.org becomes an optional fallback for public links only.
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    url        TEXT NOT NULL,
    fetched_at TEXT NOT NULL,          -- YYYYMMDDhhmmss (same shape as Wayback timestamps)
    status     INTEGER,
    title      TEXT,
    text       TEXT,
    sha256     TEXT,
    PRIMARY KEY (url, sha256)
);
CREATE INDEX IF NOT EXISTS ix_snap_url ON snapshots(url, fetched_at);
"""


def now_ts() -> str:
    return time.strftime("%Y%m%d%H%M%S", time.gmtime())


class SnapshotStore:
    """Thread-safe SQLite store. One row per distinct version (url + content hash)."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        self._db.executescript(SCHEMA)

    def save(self, url: str, title: str, text: str, status: int = 200, ts: str = "") -> bool:
        """Store a healthy page. Returns True if this version was new."""
        if not text or len(text) < 50:
            return False
        sha = hashlib.sha256((title + "\n" + text).encode("utf-8", "ignore")).hexdigest()
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO snapshots(url, fetched_at, status, title, text, sha256) VALUES (?,?,?,?,?,?)",
                (url, ts or now_ts(), status, title, text[:20000], sha))
            self._db.commit()
            return cur.rowcount > 0

    def reference(self, url: str, before: str = "") -> dict:
        """Latest saved healthy copy of `url` (optionally taken at or before `before`, YYYYMMDD...)."""
        q = "SELECT url, fetched_at, title, text FROM snapshots WHERE url = ?"
        args: list = [url]
        if before:
            q += " AND fetched_at <= ?"
            args.append(before.ljust(14, "9")[:14])
        q += " ORDER BY fetched_at DESC LIMIT 1"
        with self._lock:
            row = self._db.execute(q, args).fetchone()
            if not row and before:   # nothing old enough: fall back to the oldest copy we have
                row = self._db.execute(
                    "SELECT url, fetched_at, title, text FROM snapshots WHERE url = ? ORDER BY fetched_at ASC LIMIT 1",
                    (url,)).fetchone()
        if not row:
            return {}
        return {"url": row[0], "timestamp": row[1], "title": row[2] or "", "text": row[3] or "",
                "ok": True, "origin": "local"}

    def all_pages(self, limit: int = 200000):
        """Latest version of every stored page: (url, title, text). Used to build the search index."""
        with self._lock:
            rows = self._db.execute(
                "SELECT s.url, s.title, s.text FROM snapshots s JOIN "
                "(SELECT url, MAX(fetched_at) m FROM snapshots GROUP BY url) t "
                "ON s.url = t.url AND s.fetched_at = t.m LIMIT ?", (limit,)).fetchall()
        return rows

    def count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(DISTINCT url) FROM snapshots").fetchone()[0]


# ---------------------------------------------------------------- privacy rules

PRIVATE_SUFFIXES = (".local", ".lan", ".corp", ".internal", ".intranet", ".home", ".localdomain")


# Links into these are often a key by themselves: whoever has the address can open the document.
SHARED_DOCUMENTS = ("sharepoint.com", "onedrive.live.com", "1drv.ms", "docs.google.com", "drive.google.com", "dropbox.com",
                    "box.com")


def is_internal(url: str, extra_domains: tuple[str, ...] = ()) -> bool:
    """True for addresses that must never be sent to an outside service (e.g. archive.org)."""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return True
    if not host:
        return True
    if host == "localhost" or "." not in host or host.endswith(PRIVATE_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        pass
    if re.match(r"^(intranet|sharepoint|wiki|confluence|portal)\.", host):
        return True
    return any(host == d or host.endswith("." + d) for d in (*SHARED_DOCUMENTS, *extra_domains))
