"""Puts approved fixes into the documents of a connected SharePoint or Google Drive library, and takes them out again.

It makes the same promises as pipeline/replace.py does for files on this computer, and answers in the same words:
- a document is only replaced while it is still exactly the one the fixes were made for; if somebody edited it since,
  it is left alone;
- every replacement can be undone. If somebody edited the document after LinkGuard, undo refuses unless forced, and
  even then their version is saved first;
- everything is written to replacements.json and replace_log.csv in the folder of the scan.
"""
from __future__ import annotations

import hashlib
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from pipeline import replace as local
from pipeline.writeback import fixed_name, load_manifest, now, sha

from .common import Problem
from .sources import Changed, RemoteFile
from .web import Unreachable

EDITED = "skipped: the original was edited after the scan; scan again to fix the new version"
AT_ONCE = 6


class Library:
    def __init__(self, team, run):
        self.team, self.run = team, run

    @property
    def connection(self) -> dict:
        return self.team.connections.get(self.run.state["source"]["connection_id"])

    def check_writing(self):
        if not self.connection["allow_write"]:
            raise Problem("LinkGuard may only read this library. An admin can allow it to save fixes, under Connections.",
                          status=403)

    def _documents(self, run_dir: Path) -> list["Doc"]:
        """Every document with approved fixes."""
        state = local.load_state(run_dir)
        about = {d["path"]: d for d in self.run.state["documents"]}
        return [Doc(Path(run_dir), m, about.get(path, {}), state.get(m["rel"]) or {})
                for path, m in sorted(load_manifest(run_dir).items(), key=lambda x: x[1]["rel"])]

    # ------------------------------------------------------------ what can be done
    def overview(self, run_dir: Path) -> list[dict]:
        docs = self._documents(run_dir)
        if not docs:
            return []
        source = self.team.connections.open(self.connection)
        try:
            with ThreadPoolExecutor(AT_ONCE) as pool:
                return list(pool.map(lambda d: self._row(source, d), docs))
        finally:
            source.close()

    def _row(self, source, d: "Doc") -> dict:
        try:
            return d.row(self._status(source, d))
        except Unreachable:
            raise                            # it is the same for all the others
        except Problem as e:
            return d.row("error") | {"why": e.detail}

    def _status(self, source, d: "Doc") -> str:
        """ready / replaced / update / changed / missing / no_fixed_copy as for local files, by_hand for Google Sheets and
        Slides, and error when the service refuses to show this document."""
        if d.native in ("spreadsheet", "presentation"):
            return "by_hand"
        if not d.fixed.exists():
            return "no_fixed_copy"
        there = source.get(d.item)
        if there is None:
            return "missing"
        if d.native:                         # a Google Doc: only links are changed, so edits by others don't matter
            return "ready" if not d.active else "replaced" if d.done["mapping"] == d.mapping else "update"
        if d.active and self._same(source, there, d.done["version"], d.done["stored_sha"]):
            return "replaced" if sha(d.fixed) == d.done["fixed_sha"] else "update"
        return "ready" if self._is_original(source, there, d) else "changed"

    @staticmethod
    def _content(source, f: RemoteFile) -> bytes:
        with tempfile.TemporaryDirectory() as t:
            source.download(f, Path(t) / "x")
            return (Path(t) / "x").read_bytes()

    def _same(self, source, there: RemoteFile, version: str, digest: str) -> bool:
        """Is the document still the one with this content? The version number answers it for free; but that one also
        changes when somebody only fills in a column in SharePoint, so if it is different, the content is compared."""
        return there.version == version or digest_of(self._content(source, there)) == digest

    def _is_original(self, source, there: RemoteFile, d: "Doc", look: bool = False) -> bool:
        """Is it still what the fixes were made for? look: compare the content, whatever the version number says."""
        if d.done.get("undone_at") and self._same(source, there, d.done["restored_version"], d.done["restored_sha"]):
            return True
        row = self.team.db.one("SELECT version, sha256 FROM library_files WHERE item_id=? AND connection_id=?",
                               d.item, self.run.state["source"]["connection_id"]) or {}
        known = {d.about.get("sha256"): d.about.get("version"), row.get("sha256"): row.get("version")}
        return self._same(source, there, "" if look else known.get(d.original_sha) or "", d.original_sha)

    def _save(self, source, there: RemoteFile, content: Path) -> tuple[str, str]:
        """Save content in the library: (version, digest) of what it holds now. SharePoint adds its own properties to
        Office files, so that can differ from what was sent."""
        try:
            saved = source.upload(there, content)
        except httpx.TransportError:         # the answer got lost: was it saved or not?
            saved = source.get(there.id)
            if saved is None or saved.version == there.version:
                raise Problem("the connection broke before the document was saved; nothing was changed, so try again")
            if digest_of(self._content(source, saved)) != sha(content):
                raise Problem("the connection broke while saving; open this document and see whether it was changed")
        try:
            return saved.version, digest_of(self._content(source, saved))
        except (Problem, httpx.HTTPError):   # it is saved, only this second look failed: the version still tells
            return saved.version, sha(content)

    # ------------------------------------------------------------ doing it
    def replace_originals(self, run_dir: Path, files: list[str] | None = None, by: str = "reviewer") -> list[dict]:
        docs = {d.rel: d for d in self._documents(run_dir)}
        if files is None:
            files = [r["file"] for r in self.overview(run_dir) if r["status"] in ("ready", "update")]
        return self._each(run_dir, files, docs, self._put_in, by, "replace", "skipped: no approved fixes for this file")

    def undo(self, run_dir: Path, files: list[str] | None = None, by: str = "reviewer", force: bool = False) -> list[dict]:
        docs = {d.rel: d for d in self._documents(run_dir) if d.active}
        return self._each(run_dir, list(docs) if files is None else files, docs,
                          lambda source, d, by: self._take_out(source, d, by, force), by, "undo",
                          "skipped: not replaced, nothing to undo")

    def _each(self, run_dir: Path, files: list[str], docs: dict[str, "Doc"], step, by: str, action: str,
              unknown: str) -> list[dict]:
        self.check_writing()
        source, lock = self.team.connections.open(self.connection), threading.Lock()

        def one(rel: str) -> dict:
            d = docs.get(rel)
            if d is None:
                return {"file": rel, "status": unknown}
            try:
                status, before, after = step(source, d, by)
            except Changed:
                status, before, after = EDITED, "", ""
            except Problem as e:
                status, before, after = f"failed: {e.detail}", "", ""
            except (httpx.HTTPError, OSError) as e:
                status, before, after = f"failed: {type(e).__name__}: {e}", "", ""
            if after:                        # written down at once: what was changed over there can't be forgotten here
                with lock:
                    local._save_state(run_dir, {**local.load_state(run_dir), rel: d.done})
                    local._log(run_dir, [{"time": now(), "action": action, "file": rel, "original_path": d.place, "by": by,
                                          "status": status, "sha_before": before[:16], "sha_after": after[:16]}])
            return {"file": rel, "original_path": d.place, "status": status}
        try:
            with ThreadPoolExecutor(AT_ONCE) as pool:
                return list(pool.map(one, dict.fromkeys(files)))
        finally:
            source.close()

    def _put_in(self, source, d: "Doc", by: str) -> tuple[str, str, str]:
        """(what happened, digest before, digest after); no digest after means nothing was changed."""
        if d.native in ("spreadsheet", "presentation"):
            return "skipped: links in Google Sheets and Slides have to be changed by hand", "", ""
        if not d.fixed.exists():
            return "skipped: no fixed copy", "", ""
        there = source.get(d.item)
        if there is None:
            return "skipped: the original file is no longer there", "", ""
        if d.native:
            return self._change_doc(source, there, d, by)
        if not d.backup.exists() or sha(d.backup) != d.original_sha:
            return "skipped: backup of the original is missing or damaged, so undo would not be possible", "", ""
        ours = bool(d.active) and self._same(source, there, d.done["version"], d.done["stored_sha"])
        fixed_sha = sha(d.fixed)
        if ours and d.done["fixed_sha"] == fixed_sha:
            return "already replaced", "", ""
        if not ours and not self._is_original(source, there, d, look=True):
            return EDITED, "", ""
        before = d.done["stored_sha"] if ours else d.original_sha
        version, stored = self._save(source, there, d.fixed)
        d.done = {"doc_path": d.place, "replaced_at": now(), "by": by, "original_sha": d.original_sha, "fixed_sha": fixed_sha,
                  "stored_sha": stored, "version": version, "undone_at": ""}
        return "updated" if ours else "replaced", before, stored

    def _take_out(self, source, d: "Doc", by: str, force: bool) -> tuple[str, str, str]:
        there = source.get(d.item)
        if there is None:
            return "failed: the document is no longer in the library", "", ""
        if d.native:
            return self._change_doc_back(source, there, d, by, force)
        if not d.backup.exists() or sha(d.backup) != d.original_sha:
            return "failed: backup of the original is missing or damaged", "", ""
        if not self._same(source, there, d.done["version"], d.done["stored_sha"]):
            if not force:
                return ("skipped: the file was edited after LinkGuard changed it; undo with force to restore the original "
                        "anyway (the edited version is kept)"), "", ""
            keep = d.run_dir / "undo_saved" / (d.rel + "." + now().replace(":", "-"))
            keep.parent.mkdir(parents=True, exist_ok=True)
            source.download(there, keep)
        version, stored = self._save(source, there, d.backup)
        before, d.done = d.done["stored_sha"], {**d.done, "undone_at": now(), "undone_by": by,
                                                "restored_version": version, "restored_sha": stored}
        return "restored", before, stored

    # ------------------------------------------------------------ Google Docs: links in the live document
    def _change_doc(self, source, there: RemoteFile, d: "Doc", by: str) -> tuple[str, str, str]:
        links = d.done["links"] if d.active else []            # [old, new, text] from an earlier round
        ours = {new for _, new, _ in links}
        wanted = dict(d.mapping)
        for old, new, _ in links:                              # approved again with another address
            if d.mapping.get(old, new) != new:
                wanted.setdefault(new, d.mapping[old])
        done = source.change_links(there, lambda found: [wanted.get(url) for url, _ in found])
        if not done:
            return ("already replaced" if d.active else
                    "skipped: these links are not in the document any more, or they are smart chips"), "", ""
        again = {(new, text): to for new, to, text in done}
        links = [[old, again.get((new, text), new), text] for old, new, text in links]
        links += [x for x in done if x[0] not in ours]
        status = "updated" if d.active else "replaced"
        d.done = {"doc_path": d.place, "replaced_at": now(), "by": by, "original_sha": d.original_sha,
                  "mapping": d.mapping, "links": links, "undone_at": ""}
        return status, d.original_sha, sha(d.fixed)

    def _change_doc_back(self, source, there: RemoteFile, d: "Doc", by: str, force: bool) -> tuple[str, str, str]:
        unclear = False

        def choose(found: list[tuple[str, str]]) -> list[str | None]:
            """The old address for every link that is still as LinkGuard left it. Which ones those are is only clear when
            there are exactly as many as LinkGuard changed."""
            nonlocal unclear
            old: dict[tuple[str, str], list[str]] = {}
            for was, new, text in d.done["links"]:
                old.setdefault((new, text), []).append(was)
            unclear = not force and any(found.count(link) != len(x) for link, x in old.items())
            return [None if unclear or not old.get(link) else old[link].pop(0) for link in found]

        done = source.change_links(there, choose)
        if unclear and not done:
            return ("skipped: some of these links were changed after LinkGuard, or the same link is in the document "
                    "elsewhere; undo with force to put back the ones that are left, or use the version history in "
                    "Google Docs"), "", ""
        if not done:
            return "failed: none of these links are in the document any more", "", ""
        d.done = {**d.done, "undone_at": now(), "undone_by": by}
        return "restored", sha(d.fixed), d.original_sha


class Doc:
    """One document with approved fixes: where its copies are, and what was done with it so far (`done`)."""

    def __init__(self, run_dir: Path, entry: dict, about: dict, done: dict):
        self.run_dir, self.about, self.done = run_dir, about, done
        self.rel, self.original_sha, self.mapping = entry["rel"], entry["original_sha"], entry.get("mapping") or {}
        self.fixed = run_dir / "fixed" / fixed_name(Path(self.rel))
        self.backup = run_dir / "backup" / self.rel
        self.item, self.native = about.get("item_id", ""), about.get("native", "")
        self.place = about.get("remote_path") or self.rel

    @property
    def active(self) -> bool:
        return bool(self.done) and not self.done.get("undone_at")

    def row(self, status: str) -> dict:
        out = {"file": self.rel, "original_path": self.place, "web_url": self.about.get("web_url", ""),
               "fixed_copy": fixed_name(Path(self.rel)).as_posix(), "changes": len(self.mapping),
               "replaced_at": self.done.get("replaced_at", ""), "replaced_by": self.done.get("by", ""),
               "undone_at": self.done.get("undone_at", ""), "status": status}
        if status == "by_hand":
            out["links"] = [{"old": old, "new": new} for old, new in self.mapping.items()]
        return out


def digest_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()
