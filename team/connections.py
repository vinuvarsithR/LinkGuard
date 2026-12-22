"""Saved connections to SharePoint and Google Drive, and the local copy of each library that gets scanned.

The copy (workspace/mirrors/<id>/) has the same folders and names as the library, so links between its documents lead to
the same places. Only documents LinkGuard can read are downloaded, and after the first time only the ones that changed.
All other files are there as empty files, just so that a link to a picture or an archive is not called broken.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path, PurePosixPath

from pipeline.extract import sha256, wanted

from .common import Problem, as_bool, clean_text, iso
from .sources import RemoteFile
from .sources.gdrive import GoogleDrive
from .sources.sharepoint import SharePoint
from .web import Unreachable

TYPES = {"sharepoint": SharePoint, "gdrive": GoogleDrive}
FORM = {"sharepoint": ("tenant_id", "client_id", "site_url", "library", "folder"),
        "gdrive": ("folder_url", "folder_name", "robot_email")}
SUFFIX = {"document": ".html", "spreadsheet": ".xlsx", "presentation": ".pptx"}      # local copies of Google's formats
DOC_TYPE = {"document": "gdoc", "spreadsheet": "gsheet", "presentation": "gslides"}
MAX_MB = 100
DOWNLOADS = 6                  # at the same time


class Connections:
    _locks: dict[tuple[str, int], threading.Lock] = {}

    def __init__(self, team):
        self.team, self.db = team, team.db

    # ------------------------------------------------------------ the list
    def get(self, connection_id) -> dict:
        r = self.db.one("SELECT * FROM connections WHERE id=?", str(connection_id))
        if not r:
            raise Problem("That connection is not there any more", status=404)
        return dict(r, settings=json.loads(r["settings"]), allow_write=bool(r["allow_write"]))

    def list(self) -> list[dict]:
        return [self.get(r["id"]) for r in self.db.all("SELECT id FROM connections ORDER BY name COLLATE NOCASE, id")]

    def public(self, c: dict, with_settings: bool) -> dict:
        s = c["settings"]
        out = {"id": c["id"], "type": c["type"], "name": c["name"], "place": s.get("place", ""),
               "allow_write": c["allow_write"], "files": c["files"], "last_sync_at": iso(c["last_sync_at"]),
               "error": c["error"]}
        if with_settings:
            out["settings"] = {k: s.get(k, "") for k in FORM[c["type"]]} | {"has_secret": True}
        return out

    def _from_form(self, body: dict, old: dict | None) -> tuple[str, dict, str, bool]:
        """(type, settings, secret, allow_write) from the form, with what was saved before filling the gaps."""
        kind = old["type"] if old else str(body.get("type") or "")
        if kind not in TYPES:
            raise Problem("Choose SharePoint or Google Drive", field="type")
        source, form = TYPES[kind], body.get("settings") or {}
        before = old["settings"] if old else {}
        settings = source.clean(form, before)
        typed = form.get(source.secret_field)
        if typed:
            secret = source.secret_from(str(typed))
        elif not old:
            raise Problem(source.ask_secret, field=source.secret_field)
        elif source.same_account(settings, before):
            secret = self.team.vault.open(old["secret"])["secret"]
        else:                                        # a saved secret is never used for something it was not typed for
            raise Problem(source.ask_secret + " again, because the account has changed", field=source.secret_field)
        return kind, settings, secret, as_bool(body.get("allow_write", old["allow_write"] if old else False))

    def _look_up(self, form: tuple[str, dict, str, bool]) -> dict:
        kind, settings, secret, allow_write = form
        source = TYPES[kind](settings, secret, allow_write)
        try:
            found = source.find()
            source.s = found["settings"]
            found["settings"]["place"] = source.place()
            return found
        finally:
            source.close()

    def test(self, body: dict) -> dict:
        found = self._look_up(self._from_form(body, self.get(body["id"]) if body.get("id") else None))
        return {"ok": True, "message": found["message"], "libraries": found["libraries"]}

    def save(self, body: dict, connection_id: int = 0) -> dict:
        old = self.get(connection_id) if connection_id else None
        name = clean_text(body.get("name", old["name"] if old else None), "name", "a name")
        if old and set(body) <= {"name"}:            # only a new name: no need to ask the service
            self.db.run("UPDATE connections SET name=? WHERE id=?", name, connection_id)
            return self.get(connection_id)
        form = self._from_form(body, old)
        settings = self._look_up(form)["settings"]
        kind, _, secret, allow_write = form
        values = (name, int(allow_write), json.dumps(settings), self.team.vault.seal({"secret": secret}))
        if old:
            self.db.run("UPDATE connections SET name=?, allow_write=?, settings=?, secret=?, error='' WHERE id=?",
                        *values, connection_id)
        else:
            connection_id = self.db.run("INSERT INTO connections(name, allow_write, settings, secret, type, created_at) "
                                        "VALUES (?,?,?,?,?,?)", *values, kind, time.time()).lastrowid
        return self.get(connection_id)

    def remove(self, connection_id: int):
        c = self.get(connection_id)
        for s in self.team.schedules.list():
            if s["source"].get("connection_id") == connection_id:
                raise Problem(f"The schedule {s['name']} scans this library. Delete or change that schedule first.",
                              status=409)
        with self._lock_of(c):
            self.db.run("DELETE FROM connections WHERE id=?", connection_id)
            shutil.rmtree(self.folder(c), ignore_errors=True)          # our own copy, not the library

    def open(self, c: dict):
        """The source object of a saved connection."""
        return TYPES[c["type"]](c["settings"], self.team.vault.open(c["secret"])["secret"], c["allow_write"])

    def folder(self, c: dict) -> Path:
        return self.team.work / "mirrors" / str(c["id"])

    def _lock_of(self, c: dict) -> threading.Lock:
        return self._locks.setdefault((str(self.team.work), c["id"]), threading.Lock())

    # ------------------------------------------------------------ the local copy
    def sync(self, c: dict, run) -> dict:
        """Bring the local copy up to date. If the library can't be listed completely, nothing is changed or deleted."""
        with self._lock_of(c):                       # two scans of one library: one after the other
            run.emit("stage", {"stage": "sync", "status": "running"})
            source = self.open(c)
            try:
                done = self._sync(c, source, run)
            except Problem as e:
                self.db.run("UPDATE connections SET error=? WHERE id=?", e.detail, c["id"])
                raise
            finally:
                source.close()
            self.db.run("UPDATE connections SET error='', last_sync_at=?, files=? WHERE id=?",
                        time.time(), done["files"], c["id"])
            run.emit("stage", {"stage": "sync", "status": "done", **done})
            return done

    def _sync(self, c: dict, source, run) -> dict:
        folder, listed = self.folder(c), {}
        for f in source.files():
            listed[f.id] = f
            if len(listed) % 1000 == 0:
                run.emit("progress", {"stage": "sync", "done": len(listed), "total": 0})
        files = list(listed.values())
        rel = local_names(files)
        known = {r["item_id"]: r for r in self.db.all("SELECT * FROM library_files WHERE connection_id=?", c["id"])}
        limit = int(float(self.team.settings.get("library_max_file_mb") or MAX_MB) * 1_000_000)

        why = {}                                     # item id -> why its content is not here
        for f in files:
            if not wanted(PurePosixPath(rel[f.id])):
                why[f.id] = NAME_ONLY
            elif f.refused or f.size > limit:
                why[f.id] = f.refused or f"it is larger than {limit // 1_000_000} MB"

        def is_here(f: RemoteFile) -> bool:
            k = known.get(f.id)
            return bool(k and not k["skipped"] and k["version"] == f.version and (folder / k["rel_path"]).is_file())

        documents = [f for f in files if why.get(f.id) != NAME_ONLY]
        here = [f for f in documents if f.id not in why and is_here(f)]
        same = {f.id for f in here}
        todo = [f for f in documents if f.id not in why and f.id not in same]
        folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)       # company documents: nobody else's business
        folder.mkdir(exist_ok=True)
        need, free = sum(f.size for f in todo), shutil.disk_usage(folder).free
        if need + 500_000_000 > free:
            raise Problem(f"Not enough disk space: the new documents need {need / 1e9:.1f} GB and only {free / 1e9:.1f} "
                          "GB is free on the LinkGuard computer.", status=507)

        self._rearrange(folder, known, rel, here)
        self.db.many("DELETE FROM library_files WHERE connection_id=? AND item_id=?",
                     [(c["id"], item) for item in known if item not in listed])
        rows = [self._row(c, f, rel[f.id], known[f.id]["sha256"]) for f in here]
        for f in files:
            if f.id in why:
                empty_file(folder / rel[f.id])
                rows.append(self._row(c, f, rel[f.id], "", why[f.id]))
        self._note([r for r in rows if r != tuple(known.get(r[1], {}).values())])

        failed, step = 0, max(1, len(todo) // 200)
        with ThreadPoolExecutor(DOWNLOADS) as pool:
            jobs = {pool.submit(self._fetch, source, f, folder, rel[f.id], limit): f for f in todo}
            try:
                for n, job in enumerate(as_completed(jobs), start=1):
                    f = jobs[job]
                    try:
                        self._note([self._row(c, f, rel[f.id], job.result())])
                    except Unreachable:
                        raise
                    except Problem as e:             # this one document only: tried again at the next scan
                        failed += 1
                        empty_file(folder / rel[f.id])
                        self._note([self._row(c, f, rel[f.id], "", e.detail)])
                    if n % step == 0 or n == len(todo):
                        run.emit("progress", {"stage": "sync", "done": n, "total": len(todo)})
            except BaseException:
                pool.shutdown(wait=True, cancel_futures=True)
                raise
        shutil.rmtree(folder / PARTS, ignore_errors=True)
        fetched = len(todo) - failed
        return {"files": len(documents), "downloaded": fetched, "unchanged": len(here),
                "skipped": len(documents) - len(here) - fetched}

    def _rearrange(self, folder: Path, known: dict, rel: dict, here: list[RemoteFile]):
        """Follow renames and deletions in the library. A renamed document whose content is the same is moved, in two
        steps, because two documents may have swapped names."""
        moving = [(folder / known[f.id]["rel_path"], folder / PARTS / f"moving-{n}", folder / rel[f.id])
                  for n, f in enumerate(here) if known[f.id]["rel_path"] != rel[f.id]]
        (folder / PARTS).mkdir(exist_ok=True)
        for old, between, _ in moving:
            os.replace(old, between)
        gone = [k["rel_path"] for item, k in known.items() if rel.get(item) != k["rel_path"]]
        for path in gone:
            (folder / path).unlink(missing_ok=True)
        for _, between, new in moving:
            new.parent.mkdir(parents=True, exist_ok=True)
            os.replace(between, new)
        for at, _, _ in os.walk(folder, topdown=False) if gone else ():
            if Path(at) not in (folder, folder / PARTS):
                try:
                    os.rmdir(at)                     # only works when it is empty
                except OSError:
                    pass

    def _fetch(self, source, f: RemoteFile, folder: Path, rel: str, limit: int) -> str:
        """Download one document next to its place and swap it in, so that a scan never reads half a file."""
        part, place = folder / PARTS / hashlib.sha256(f.id.encode()).hexdigest(), folder / rel
        try:
            source.download(f, part, limit)
            digest = sha256(part)
            if f.modified:
                os.utime(part, (f.modified, f.modified))
            place.parent.mkdir(parents=True, exist_ok=True)
            for attempt in range(10):
                try:
                    os.replace(part, place)
                    break
                except PermissionError:              # Windows: another scan is reading the old one right now
                    if attempt == 9:
                        raise
                    time.sleep(0.5)
            return digest
        except OSError as e:
            if e.errno == errno.ENOSPC:
                raise Unreachable("The disk of the LinkGuard computer is full.")
            raise Problem(f"it could not be saved on the LinkGuard computer ({e.strerror or e})")

    @staticmethod
    def _row(c: dict, f: RemoteFile, rel: str, sha256: str, skipped: str = "") -> tuple:
        return c["id"], f.id, rel, f.path, f.web_url, f.version, f.native, f.size, skipped, sha256

    def _note(self, rows: list[tuple]):
        self.db.many("INSERT OR REPLACE INTO library_files(connection_id, item_id, rel_path, remote_path, web_url, version, "
                     "native, size, skipped, sha256) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)

    # ------------------------------------------------------------ for scans
    def scan(self, c: dict) -> "LibraryScan":
        return LibraryScan(self, c)

    def links(self) -> list["LibraryLinks"]:
        """For every scan: links into a connected library are looked up there instead of on the web."""
        out = []
        for c in self.list():
            try:
                out.append(LibraryLinks(self, c))
            except Problem:                          # its saved secret can't be read: scans go on without it
                pass
        return out


NAME_ONLY = "name only"        # library_files.skipped of files that are not documents
PARTS = ".parts"               # unfinished downloads; a scan does not look into folders that start with a dot


class LibraryScan:
    """What a Run needs to know about a connected library (see pipeline/runner.py: prepare and describe)."""

    def __init__(self, connections: Connections, c: dict):
        self.connections, self.c = connections, c
        self.folder = connections.folder(c)
        self.rows: dict[str, dict] = {}

    def prepare(self, run):
        run.state["sync"] = self.connections.sync(self.c, run)
        rows = self.connections.db.all("SELECT * FROM library_files WHERE connection_id=? AND skipped<>?",
                                       self.c["id"], NAME_ONLY)
        self.rows = {r["rel_path"]: r for r in rows}

    def describe(self, doc) -> dict:
        r = self.rows.get(Path(doc.path).relative_to(self.folder).as_posix())
        if r is None:
            return {}
        out = {k: r[k] for k in ("item_id", "remote_path", "web_url", "native", "version")}
        if r["native"]:
            out |= {"name": PurePosixPath(r["remote_path"]).name, "doc_type": DOC_TYPE[r["native"]]}
        if r["skipped"]:
            out |= {"status": "skipped", "why": r["skipped"]}
        return out


class LibraryLinks:
    """Links into one connected library, for the checker. The account of a connection can open what a visitor can't."""

    def __init__(self, connections: Connections, c: dict):
        self.connections, self.c = connections, c
        self.source = connections.open(c)
        self.off = False

    def owns(self, url: str) -> bool:
        return self.source.owns(url)

    def look(self, url: str) -> tuple[str, str] | None:
        if self.off:
            return None
        try:
            return self.source.look(url)
        except Unreachable:
            self.off = True                          # don't wait for it again for every single link
        except Problem:
            pass
        return None

    def moved(self, url: str) -> list[tuple[str, str]]:
        """(address, path) of documents with the same name elsewhere in the library, for a link that is broken."""
        name = (self.source.path_in_library(url) or "").rsplit("/", 1)[-1]
        if not name:
            return []
        like = "%/" + re.sub(r"([\\%_])", r"\\\1", name)
        rows = self.connections.db.all(
            "SELECT remote_path FROM library_files WHERE connection_id=? AND '/' || remote_path LIKE ? ESCAPE '\\' "
            "ORDER BY length(remote_path) LIMIT 3", self.c["id"], like)
        return [(self.source.address_of(r["remote_path"]), r["remote_path"]) for r in rows]


# ---------------------------------------------------------------- names

RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.I)        # not allowed as file names on Windows


def safe_name(name: str) -> str:
    """One folder or file name, changed as little as possible so that every computer accepts it. The result can't
    lead anywhere else: no slashes, and never "..".  """
    v = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", name).strip().rstrip(". ")
    if not v or RESERVED.fullmatch(v):
        v = "_" + v
    if len(v.encode("utf-8")) > 200:                 # Linux allows 255 bytes, and an Indian letter takes three
        stem, dot, ext = v.rpartition(".")
        ext = dot + ext if stem and len(ext) <= 10 else ""
        tag = "~" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:6]
        v = v.encode("utf-8")[:190 - len(ext)].decode("utf-8", "ignore").rstrip(". ") + tag + ext
    return v


def local_names(files: list[RemoteFile]) -> dict[str, str]:
    """item id -> path in the local copy. Google Drive allows two files with one name in a folder; the second one gets a
    mark. Compared without upper and lower case, because Windows does not tell them apart either."""
    paths = {}
    for f in files:
        parts = [safe_name(p) for p in f.parts]
        parts[-1] += SUFFIX.get(f.native, "")
        paths[f.id] = "/".join(parts)
    folders = {str(up).casefold() for p in set(paths.values()) for up in PurePosixPath(p).parents}
    taken, out = set(), {}
    for item, path in sorted(paths.items(), key=lambda x: (x[1].casefold(), x[0])):
        if path.casefold() in taken or path.casefold() in folders:
            p = PurePosixPath(path)
            path = str(p.with_name(f"{p.stem}~{hashlib.sha256(item.encode()).hexdigest()[:6]}{p.suffix}"))
        taken.add(path.casefold())
        out[item] = path
    return out


def empty_file(path: Path):
    try:
        if not path.is_file() or path.stat().st_size:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
    except OSError:                                  # a name this computer refuses
        pass
