"""What the web interface shows, read from the finished scans in workspace/runs.

  overview        every folder being looked after, what broke since its last scan, the fixes made so far
  one scan        its links, documents, offered fixes and changes, a page at a time (a big scan has 100k rows)
  backing         which rule or model stands behind each fix, in words a reviewer can check

Nothing here changes a document. The only file written is digest.json inside each run folder: a small summary, so that
the history page does not have to read every full results.json again. It is rebuilt whenever results.json changes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import string
import tempfile
import threading
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from .extract import SUPPORTED
from .writeback import fixed_files, fixed_name

DIGEST_VERSION = 2
PROBLEM = ("broken", "wrong")
GROUPS = ("ok", "broken", "wrong", "unknown")
NEW_LINKS_KEPT = 50        # details of newly broken links kept in a digest (the count is always exact)
FIXES_KEPT = 50
HAND_ONLY = {"spreadsheet": "in a Google Sheet", "presentation": "in Google Slides"}   # LinkGuard can't write into these
BACKERS = ("rules", "match", "search", "keywords", "person")     # what can stand behind a fix, counted on the home page


# ---------------------------------------------------------------- small helpers

def run_time(run_id: str, fallback: float | None = None) -> str:
    """Run ids start with the local time the scan began: 20261222-091129-a327 -> ISO time with its zone."""
    try:
        return dt.datetime.strptime(run_id[:15], "%Y%m%d-%H%M%S").astimezone().isoformat()
    except ValueError:
        return dt.datetime.fromtimestamp(fallback or 0).astimezone().isoformat()


def is_address(text: str) -> bool:
    return bool(re.match(r"\s*(https?://|www\.|mailto:|file:)", text or "", re.I))


def squash(text: str, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def natural(text: str) -> list:
    """Sort key that puts page 2 before page 10."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text)]


def model_on(models: dict | None, name: str) -> bool:
    return str((models or {}).get(name, "")).startswith("on")


def backing(cand: dict, models: dict | None) -> list[dict]:
    """Who stands behind an offered address: the rules, the match model and the search model, each with its verdict.

    verdict: yes (supports it) | no (does not) | unsure | unused (had no part in it) | off (not installed)."""
    reasons = " ".join(cand.get("reasons") or [])
    bucket, prob, rank = cand.get("bucket"), cand.get("model_prob"), cand.get("search_rank")
    out = []

    if cand.get("source") == "library":
        rules = ("unsure", (cand.get("reasons") or ["A document with the same name is at another place"])[0])
    elif cand.get("unverified"):
        rules = ("unsure", "A strong lead, but there was nothing to compare the page with")
    elif cand.get("veto"):
        rules = ("no", cand["veto"])
    elif cand.get("source") == "wayback":
        rules = ("yes", "A saved copy of the original page itself")
    elif cand.get("source") == "local_file":
        rules = ("yes", "A file with the same name is in the folder") if "the same name" in reasons else \
                ("unsure", "A file with a similar name is in the folder")
    elif "Rule-certain" in reasons:
        rules = ("yes", "Same site, and the page matches the saved original almost exactly")
    elif bucket in ("AUTO", "SUGGEST"):
        rules = ("yes", "The page is a good match for the saved original")
    else:
        rules = ("no", "The page is too different from the saved original")
    out.append({"who": "rules", "verdict": rules[0], "text": rules[1]})

    if prob is not None:
        agrees = "yes" if bucket in ("AUTO", "SUGGEST") else ("no" if prob < 0.5 else "unsure")
        # the score is not a measured chance of being right (see training/RESULTS.md), so it is never called "sure" or 100%
        score = "over 99%" if prob >= .995 else "under 1%" if prob < .005 else f"{prob:.0%}"
        says = {"yes": "Says it is the same page, score {}", "no": "Says it is another page, score {}",
                "unsure": "Leans towards the same page, score {}, but that was not enough"}[agrees]
        out.append({"who": "match", "verdict": agrees, "prob": prob, "text": says.format(score)})
    elif not model_on(models, "verifier"):
        out.append({"who": "match", "verdict": "off", "text": "Not running"})
    else:
        why = {"wayback": "Not needed: this is the original page", "local_file": "Not used for files in the folder"}
        out.append({"who": "match", "verdict": "unused",
                    "text": why.get(cand.get("source"), "Not used: no saved original to compare with")})

    trained = model_on(models, "retriever")
    if rank is not None:
        out.append({"who": "search", "verdict": "yes", "rank": rank, "trained": trained,
                    "text": f"Found it searching your own pages, result {rank}" +
                            ("" if trained else ". The trained search model is not running, so this was by keywords")})
    elif not trained:
        out.append({"who": "search", "verdict": "off", "text": "Not running"})
    else:
        out.append({"who": "search", "verdict": "unused", "text": "Not needed: the address was found another way"})
    return out


# ---------------------------------------------------------------- one scan

class View:
    """Look-ups over one finished scan, built once, so that showing 100 rows does not walk 100k."""

    def __init__(self, state: dict):
        self.state = state
        self.models = (state.get("summary") or {}).get("models") or (state.get("setup") or {}).get("models") or {}
        self.root = Path(state.get("folder") or ".")
        self.results: dict[str, dict] = state.get("results") or {}
        self.remedies: dict[str, dict] = state.get("remedies") or {}
        self._text: dict[str, str] = {}
        self.docs = {d["path"]: d for d in state.get("documents") or []}
        self.places: dict[str, list[dict]] = defaultdict(list)
        self.by_doc: dict[str, list[dict]] = defaultdict(list)
        key_of: dict[tuple[str, str], str] = {}
        for o in state.get("occurrences") or []:
            self.places[o["key"]].append(o)
            self.by_doc[o["doc_path"]].append(o)
            key_of[(self._local(o["doc_path"]), o["raw_url"])] = o["key"]
        # the change log names files as they lie in the scanned folder; a connected library is shown by its own paths
        shown = {self._local(p): d["remote_path"] for p, d in self.docs.items() if d.get("remote_path")}
        by_hand = {self._local(p): HAND_ONLY[d["native"]] for p, d in self.docs.items() if d.get("native") in HAND_ONLY}
        logged: dict[str, list[dict]] = defaultdict(list)
        for row in state.get("changes") or []:
            file = row.get("file", "")
            logged[key_of.get((file, row.get("old_url", "")), "")].append(
                {**row, "file": shown.get(file, file), "status": by_hand.get(file) or row.get("status", "")})
        # what was done to each link: "fixed" once LinkGuard put the new address in somewhere, "byhand" if it could
        # not do so anywhere (an address printed as plain text). A later approval of the same link replaces the earlier
        # one, and each round logs every place once, so only the last len(places) rows count.
        self.done: dict[str, dict] = {}
        self.fixed_in: dict[str, set[str]] = defaultdict(set)      # document -> links rewritten in it
        self.rewritten: list[tuple[str, list[dict]]] = []          # (link, its rewritten places)
        self.byhand: list[tuple[str, dict]] = []                   # (link, a place only a person can change)
        for key, rows in logged.items():
            rows = rows[-len(self.places[key]):] if key else rows
            applied = [r for r in rows if r.get("status") == "applied"]
            self.byhand += [(key, r) for r in rows if r.get("status") != "applied"]
            for r in applied:
                self.fixed_in[r.get("file", "")].add(key)
            if applied:
                self.rewritten.append((key, applied))
            if key:
                last = (applied or rows)[-1]
                self.done[key] = {"state": "fixed" if applied else "byhand", "url": last.get("new_url", ""),
                                  "by": last.get("approved_by", ""), "at": last.get("time", "")}
        self.byhand.sort(key=lambda kr: (natural(kr[1].get("file", "")), natural(kr[1].get("location", ""))))
        self.hand_in = Counter(r.get("file", "") for _, r in self.byhand)      # document -> places to change by hand

    # ---- names
    def rel(self, doc_path: str) -> str:
        """A document as people know it: its path inside the scanned folder or the connected library."""
        return (self.docs.get(doc_path) or {}).get("remote_path") or self._local(doc_path)

    def _local(self, doc_path: str) -> str:
        try:
            return Path(doc_path).relative_to(self.root).as_posix()
        except ValueError:
            return Path(doc_path).name

    def text(self, key: str) -> str:
        """The words that carry the link: the ones used most often, the shorter ones if it is a tie
        (empty if the link is a bare address everywhere)."""
        if key not in self._text:
            said = Counter(squash(o["anchor_text"]) for o in self.places.get(key, ())
                           if o.get("anchor_text") and not is_address(o["anchor_text"]))
            self._text[key] = min(said, key=lambda t: (-said[t], len(t))) if said else ""
        return self._text[key]

    def doc_names(self, key: str) -> list[str]:
        return list(dict.fromkeys(self.rel(o["doc_path"]) for o in self.places.get(key, ())))

    def _change_backing(self, key: str, row: dict) -> list[dict]:
        for c in (self.remedies.get(key) or {}).get("candidates") or []:
            if c.get("source_name") == row.get("candidate_source") and \
                    (c.get("url") == row.get("new_url") or c.get("source") == "local_file"):
                return backing(c, self.models)
        return []          # the reviewer typed an address of their own

    # ---- rows
    def is_problem(self, key: str) -> bool:
        return self.results.get(key, {}).get("group") in PROBLEM

    def link_row(self, key: str) -> dict:
        r = self.results.get(key, {})
        docs = self.doc_names(key)
        return {"key": key, "text": self.text(key), "url": r.get("url", key), "group": r.get("group", "unknown"),
                "label": r.get("label", ""), "name": r.get("name", ""), "places": len(self.places.get(key, ())),
                "docs": len(docs), "doc": docs[0] if docs else "", "since": r.get("problem_since", ""),
                "new": bool(r.get("new_problem")), "state": self.done.get(key, {}).get("state", "")}

    def fixes(self) -> list[dict]:
        """One row per link that needs a decision: safe fixes first, then the ones to look at, then the rest."""
        keys = list(self.remedies) + [k for k, r in self.results.items()
                                      if r.get("group") in PROBLEM and k not in self.remedies]
        rows = []
        for key in keys:
            cands = (self.remedies.get(key) or {}).get("candidates") or []
            decision = (self.remedies.get(key) or {}).get("decision", "MANUAL")
            offered = [c for c in cands if c.get("bucket") in ("AUTO", "SUGGEST")]
            best = offered[0] if offered else None
            if best is None and not self.is_problem(key) and key not in self.done:
                continue                      # it works and there is nothing better to offer
            row = {**self.link_row(key), "decision": decision if best else "MANUAL", "options": len(offered),
                   "byhand": sum(1 for o in self.places.get(key, ()) if not o.get("clickable"))}
            if best:
                row["best"] = {k: best.get(k) for k in ("url", "source", "source_name", "title", "title_sim", "text_sim",
                                                        "model_prob", "search_rank", "unverified", "score")}
            if key in self.done:
                row["used"] = self.done[key]["url"]
            rows.append(row)
        order = {"AUTO": 0, "SUGGEST": 1, "MANUAL": 2}
        rows.sort(key=lambda r: (order.get(r["decision"], 2), -r["places"]))
        return rows

    def quote(self, key: str) -> dict:
        """The sentence around the link, cut to a readable length, from the place that reads best."""
        best, best_score = None, -1
        for o in self.places.get(key, ())[:40]:
            ctx, words = o.get("context") or "", o.get("anchor_text") or ""
            hit = words if words and words in ctx else (o["raw_url"] if o["raw_url"] in ctx else "")
            score = (4 if hit and hit == words and not is_address(words) else 0) + (2 if hit else 0) \
                + (1 if ctx.strip() != hit.strip() else 0) + (1 if len(ctx) < 200 else 0)
            if score > best_score:
                best, best_score = (o, ctx, hit), score
        if best is None:
            return {}
        o, ctx, hit = best
        if not hit:
            before, hit, after = "", o.get("anchor_text") or o["raw_url"], ""
        else:
            i = ctx.rfind(hit) if o.get("clickable") and not is_address(hit) else ctx.find(hit)
            before, after = ctx[:i], ctx[i + len(hit):]
        before = re.split(r"https?://\S+\s*", before)[-1]          # stop at the neighbouring links
        near = re.split(r"https?://", after, maxsplit=1)
        if len(near) > 1:                                         # words that introduce the next link belong to it
            end = max(near[0].rfind(c) for c in ".!?")
            after = near[0][:end + 1] if end >= 0 else ""
        if len(before) > 150:
            before = "…" + before[-150:].split(" ", 1)[-1]
        if len(after) > 110:
            after = after[:110].rsplit(" ", 1)[0] + "…"
        return {"before": before.lstrip(" .…") if not before.startswith("…") else before, "match": hit, "after": after,
                "doc": self.rel(o["doc_path"]), "doc_name": o.get("doc_name", ""), "location": o.get("location", "")}

    def link(self, key: str) -> dict:
        """Everything the review screen shows about one link."""
        if key not in self.results:
            raise HTTPException(404, "This link is not in the scan")
        r = self.results[key]
        cands = (self.remedies.get(key) or {}).get("candidates") or []
        occ = self.places.get(key, [])
        original = {}
        arch = r.get("archive") or {}
        saved = next((c for c in cands if c.get("source") == "wayback"), None)
        when = re.search(r"(our own saved copy|the archived copy) from (\d{2} \w{3} \d{4})",
                         " ".join(x for c in cands for x in c.get("reasons") or []))
        if arch.get("title") or saved or when:
            compared = next((c["original"] for c in cands if c.get("original")), "")
            original = {"title": arch.get("title") or (saved or {}).get("title") or compared,
                        "url": (saved or {}).get("url", "") or arch.get("url", ""),
                        "date": dt.datetime.strptime(when.group(2), "%d %b %Y").date().isoformat() if when else "",
                        "own": bool(when and when.group(1).startswith("our own"))}
        offered = [c for c in cands if c.get("bucket") in ("AUTO", "SUGGEST")]
        rest = [c for c in cands if c.get("bucket") not in ("AUTO", "SUGGEST")]
        return {**self.link_row(key), "rule": r.get("rule", ""), "confidence": r.get("confidence", ""),
                "status": r.get("status", 0), "final_url": r.get("final_url", ""), "title": r.get("title", ""),
                "quote": self.quote(key), "original": original,
                "decision": (self.remedies.get(key) or {}).get("decision", "MANUAL") if offered else "MANUAL",
                "candidates": [{**c, "backing": backing(c, self.models)} for c in offered + rest],
                "where": [{"doc": self.rel(o["doc_path"]), "location": o.get("location", ""),
                           "text": squash(o.get("anchor_text", "")), "raw_url": o["raw_url"],
                           "byhand": not o.get("clickable"),
                           "web_url": (self.docs.get(o["doc_path"]) or {}).get("web_url", "")} for o in occ[:200]],
                "byhand": sum(1 for o in occ if not o.get("clickable")), "done": self.done.get(key)}

    def doc_row(self, path: str) -> dict:
        d = self.docs[path]
        keys = {o["key"] for o in self.by_doc.get(path, ())}
        groups = dict.fromkeys(GROUPS, 0)
        for k in keys:
            groups[self.results.get(k, {}).get("group", "unknown")] += 1
        # fixed here: rewritten in this document (the same address may still wait in another one)
        fixed = {g: 0 for g in PROBLEM}
        for k in self.fixed_in.get(self.rel(path), ()):
            if self.is_problem(k):
                fixed[self.results[k]["group"]] += 1
        return {"doc": self.rel(path), "name": d.get("name", ""), "type": d.get("doc_type", ""), "title": d.get("title", ""),
                "links": len(keys), "groups": groups, "problems": groups["broken"] + groups["wrong"],
                "open": sum(1 for k in keys if self.is_problem(k) and k not in self.done),
                "hand": self.hand_in[self.rel(path)],
                "fixed": sum(fixed.values()), "fixed_groups": fixed, "web_url": d.get("web_url", ""),
                "error": "" if d.get("status") in ("ok", "", None) else str(d.get("status")), "why": d.get("why", "")}

    def doc_rows(self) -> list[dict]:
        rows = [self.doc_row(p) for p in self.docs]
        rows.sort(key=lambda r: (-r["open"], -r["hand"], -r["problems"], r["doc"].lower()))
        return rows

    def _change(self, key: str, row: dict) -> dict:
        return {"key": key, "text": self.text(key), "old": row.get("old_url", ""), "new": row.get("new_url", ""),
                "doc": row.get("file", ""), "by": row.get("approved_by", ""), "at": row.get("time", "")}

    def made(self) -> list[dict]:
        """Links LinkGuard has rewritten, the latest first, each with the documents it was in and who backed it."""
        rows = [{**self._change(key, places[-1]), "doc": places[0].get("file", ""), "places": len(places),
                 "docs": len({p.get("file", "") for p in places}), "backing": self._change_backing(key, places[-1])}
                for key, places in self.rewritten]
        return sorted(rows, key=lambda r: r["at"], reverse=True)

    def left_by_hand(self) -> list[dict]:
        """Approved places that a person has to change, in document order. `why` is empty for plain text, the usual case."""
        opens = {d["remote_path"]: d.get("web_url", "") for d in self.docs.values() if d.get("remote_path")}
        return [{**self._change(key, row), "location": row.get("location", ""), "web_url": opens.get(row.get("file", ""), ""),
                 "why": "" if row.get("status", "").startswith("reported") else row.get("status", "")}
                for key, row in self.byhand]


# ---------------------------------------------------------------- digests

def describe_source(state: dict, demo_dir: Path, uploads_dir: Path) -> dict:
    """What was scanned: {"type": folder | upload | demo | sharepoint | gdrive, "name": ..., "path": ...}"""
    folder = Path(state.get("folder") or ".")
    src = dict(state.get("source") or {})
    if not src.get("type"):
        try:
            full = folder.resolve()
            if full == demo_dir.resolve():
                src["type"] = "demo"
            elif uploads_dir.resolve() in full.parents:
                src["type"] = "upload"
        except OSError:
            pass
        src.setdefault("type", "folder")
    docs = state.get("documents") or []
    if src["type"] == "demo":
        src["name"] = "Sample documents"
    elif src["type"] == "upload":
        first = docs[0]["name"] if docs else "Dropped files"
        src["name"] = first if len(docs) < 2 else f"{first} and {len(docs) - 1} more"
    elif src["type"] == "folder" or not src.get("name"):
        src["name"] = folder.name or str(folder)
    src["path"] = str(folder) if src["type"] == "folder" else ""
    who = src.get("connection_id") or ("demo" if src["type"] == "demo" else os.path.normcase(str(folder)))
    src["id"] = hashlib.sha1(f"{src['type']}:{who}".encode()).hexdigest()[:10]
    return src


def make_digest(run_id: str, state: dict, source: dict, at: str) -> dict:
    view = View(state)
    summary = state.get("summary") or {}
    groups = {g: (summary.get("groups") or {}).get(g, 0) for g in GROUPS}
    problems = [k for k in view.results if view.is_problem(k)]
    fixed = {g: 0 for g in PROBLEM}
    for k in problems:
        fixed[view.results[k]["group"]] += view.done.get(k, {}).get("state") == "fixed"
    byhand = sum(1 for k in problems if view.done.get(k, {}).get("state") == "byhand")
    waiting = [r for r in view.fixes() if not r["state"]]
    todo = [r for r in waiting if r["group"] in PROBLEM]
    made = view.made()
    docs = view.doc_rows()
    unread = [r for r in docs if r["error"]]
    backed = dict.fromkeys(BACKERS, 0)
    for m in made:
        yes = [b for b in m["backing"] if b["verdict"] == "yes"]
        for b in yes or [{"who": "person"}]:
            backed["keywords" if b["who"] == "search" and not b.get("trained") else b["who"]] += 1
    return {
        "id": run_id, "at": at, "source": source, "started_by": state.get("started_by"),
        "documents": len(view.docs), "links": len(state.get("occurrences") or []), "unique": len(view.results),
        "seconds": summary.get("seconds"), "private": bool(summary.get("private")), "offline": summary.get("offline", 0),
        "groups": groups, "problems": len(problems), "fixed": sum(fixed.values()), "fixed_groups": fixed,
        # every problem is in exactly one of these: fixed, byhand (approved, but LinkGuard could not put it in anywhere),
        # safe (a certain fix is ready), look (a suggestion to check), nothing (no replacement found)
        "byhand": byhand, "open": len(todo),
        # documents with a link that waits for a decision
        "touched": sum(1 for r in docs if r["open"]),
        # single places left to a person, also for links that were fixed elsewhere
        "hand": len(view.byhand),
        "safe": sum(1 for r in todo if r["decision"] == "AUTO"),
        "look": sum(1 for r in todo if r["decision"] == "SUGGEST"),
        "nothing": sum(1 for r in todo if r["decision"] == "MANUAL"),
        # still works, but the site has moved the page for good, so the address can be brought up to date
        "moved": sum(1 for r in waiting if r["group"] == "ok" and r["decision"] != "MANUAL"),
        "models": {m: model_on(view.models, m) for m in ("retriever", "verifier", "page_state")},
        "worst": [r for r in docs[:8] if r["open"] or r["hand"]],
        # documents that could not be opened, so that nobody takes them for checked
        "unread": len(unread), "unread_docs": unread[:5],
        "made": made[:FIXES_KEPT], "made_total": len(made), "backed": backed, "since": None,
    }


def compare(view: View, groups_before: dict[str, str], before: dict) -> dict:
    """What changed since the scan before this one, for the same folder.

    new: problems now that were not problems then. Of these, `added` were not in the documents at all last time, and
    `open` still wait for a decision. back: problems then that work now. gone: problems then whose link is no longer in
    the documents."""
    new = [k for k in view.results if view.is_problem(k) and groups_before.get(k) not in PROBLEM]
    old = [k for k, g in groups_before.items() if g in PROBLEM]
    new.sort(key=lambda k: (k in view.done, k not in groups_before, -len(view.places.get(k, ()))))
    return {"id": before["id"], "at": before["at"], "new": len(new),
            "open": sum(1 for k in new if k not in view.done),
            "added": sum(1 for k in new if k not in groups_before),
            "back": sum(1 for k in old if view.results.get(k, {}).get("group") == "ok"),
            "gone": sum(1 for k in old if k not in view.results),
            "links": [view.link_row(k) for k in new[:NEW_LINKS_KEPT]]}


class History:
    """Digests of every scan on disk. Safe to call from several requests at once."""

    def __init__(self, runs_dir: Path, demo_dir: Path, uploads_dir: Path):
        self.runs_dir, self.demo_dir, self.uploads_dir = Path(runs_dir), Path(demo_dir), Path(uploads_dir)
        self._lock = threading.Lock()
        self._seen: dict[str, tuple[list, dict]] = {}
        self._new: dict[tuple[str, str], set[str]] = {}

    @staticmethod
    def _signature(results: Path) -> list:
        st = results.stat()
        return [DIGEST_VERSION, st.st_size, st.st_mtime_ns]

    def _read(self, run_dir: Path) -> dict | None:
        """The saved digest, if it still belongs to this results.json."""
        try:
            sig = self._signature(run_dir / "results.json")
        except OSError:
            return None
        hit = self._seen.get(run_dir.name)
        if hit and hit[0] == sig:
            return hit[1]
        try:
            saved = json.loads((run_dir / "digest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if saved.get("signature") != sig:
            return None
        self._seen[run_dir.name] = (sig, saved["digest"])
        return saved["digest"]

    def _old_since(self, run_dir: Path, view: View) -> dict | None:
        """The comparison in an outdated digest. Approving fixes changes results.json but not which links broke, so only
        their state is brought up to date. None if it has to be made again: it keeps the first 50 links only."""
        try:
            saved = json.loads((run_dir / "digest.json").read_text(encoding="utf-8"))
            since = saved["digest"]["since"] if saved["signature"][0] == DIGEST_VERSION else None
            if not since or since["new"] > len(since["links"]):
                return None
            rows = sorted((view.link_row(r["key"]) for r in since["links"]), key=lambda r: bool(r["state"]))
            return {**since, "open": sum(not r["state"] for r in rows), "links": rows}
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return None

    def all(self) -> list[dict]:
        """Every finished scan, newest first."""
        with self._lock:
            dirs = sorted((d for d in self.runs_dir.glob("*") if (d / "results.json").exists()), key=lambda d: d.name)
            for gone in set(self._seen) - {d.name for d in dirs}:
                del self._seen[gone]
            out: list[dict] = []
            latest: dict[str, dict] = {}                 # source id -> digest of its previous scan
            groups: tuple[str, dict[str, str]] = ("", {})   # the last scan read in full, to compare the next one with
            for d in dirs:
                digest = self._read(d)
                if digest is None:
                    try:
                        sig = self._signature(d / "results.json")
                        state = json.loads((d / "results.json").read_text(encoding="utf-8"))
                        source = describe_source(state, self.demo_dir, self.uploads_dir)
                        digest = make_digest(d.name, state, source, run_time(d.name, sig[2] / 1e9))
                    except (OSError, ValueError, KeyError, TypeError) as e:
                        print(f"scan {d.name} could not be read for the history: {type(e).__name__}: {e}")
                        continue
                    before = latest.get(source["id"])
                    if before is not None:
                        view = View(state)
                        since = self._old_since(d, view)
                        if since is None or since.get("id") != before["id"]:
                            if groups[0] != before["id"]:
                                groups = (before["id"], self._groups(before["id"]))
                            since = compare(view, groups[1], before)
                        digest["since"] = since
                    groups = (d.name, {k: r.get("group", "") for k, r in (state.get("results") or {}).items()})
                    self._save(d, sig, digest)
                latest[digest["source"]["id"]] = digest
                out.append(digest)
            return out[::-1]

    def newly_broken(self, run_id: str) -> set[str]:
        """Keys of all links that broke since the scan before. A digest keeps the first 50; if there are more, the two
        scans are compared again, and the answer for the last scan asked about is kept."""
        since = next((d["since"] for d in self.all() if d["id"] == run_id), None) or {}
        known = {r["key"] for r in since.get("links", [])}
        if since.get("new", 0) <= len(known):
            return known
        both = (run_id, since["id"])
        if both not in self._new:
            try:
                now, before = self._groups(run_id), self._groups(since["id"])
            except (OSError, ValueError):
                return known
            self._new = {both: {k for k, g in now.items() if g in PROBLEM and before.get(k) not in PROBLEM}}
        return self._new[both]

    def _groups(self, run_id: str) -> dict[str, str]:
        state = json.loads((self.runs_dir / run_id / "results.json").read_text(encoding="utf-8"))
        return {k: r.get("group", "") for k, r in (state.get("results") or {}).items()}

    def _save(self, run_dir: Path, sig: list, digest: dict):
        self._seen[run_dir.name] = (sig, digest)
        tmp = run_dir / "digest.tmp"
        try:
            tmp.write_text(json.dumps({"signature": sig, "digest": digest}), encoding="utf-8")
            tmp.replace(run_dir / "digest.json")
        except OSError as e:                # a read-only workspace still works, only slower
            print("history cache not saved:", e)


def libraries(digests: list[dict]) -> list[dict]:
    """Scans grouped by what was scanned, the most recently scanned first. Dropped files are one-offs, not a library;
    the sample documents only count while there is nothing real."""
    groups: dict[str, list[dict]] = {}
    for d in digests:
        if d["source"]["type"] != "upload":
            groups.setdefault(d["source"]["id"], []).append(d)
    out = [{"id": key, **{k: runs[0]["source"].get(k, "") for k in ("name", "type", "path")}, "runs": len(runs),
            "latest": runs[0]} for key, runs in groups.items()]
    real = [lib for lib in out if lib["type"] != "demo"]
    return real or out


# ---------------------------------------------------------------- folder picker

def start_places() -> list[Path]:
    """Where a person usually keeps documents, then the drives."""
    home = Path.home()
    places = [home / n for n in ("Documents", "Desktop", "Downloads", "OneDrive")] + [home]
    if os.name == "nt":
        places += [Path(f"{c}:/") for c in string.ascii_uppercase]
    else:
        places += [Path("/")]
    return [p for p in places if _is_dir(p)]


def _is_dir(p: Path) -> bool:
    try:
        return p.is_dir()
    except OSError:
        return False


def list_folder(path: Path) -> dict:
    """Folders inside `path`, and how many readable documents lie directly in it."""
    subs, docs = [], 0
    try:
        with os.scandir(path) as it:
            for e in it:
                if e.name.startswith((".", "$", "~")) or e.name in ("System Volume Information", "node_modules"):
                    continue
                try:
                    if e.is_dir():
                        subs.append(e.name)
                    elif Path(e.name).suffix.lower() in SUPPORTED:
                        docs += 1
                except OSError:
                    continue
    except PermissionError:
        raise HTTPException(403, "This folder may not be opened by the account LinkGuard runs under")
    except OSError as e:
        raise HTTPException(400, f"This folder could not be opened: {e.strerror or e}")
    return {"folders": [{"name": n, "path": str(path / n)} for n in sorted(subs, key=str.lower)], "documents": docs}


# ---------------------------------------------------------------- the API

def make_router(runs_dir: Path, uploads_dir: Path, demo_dir: Path, settings: dict, shared: bool, live_runs: dict,
                get_run, folder_allowed) -> APIRouter:
    """live_runs, get_run and folder_allowed are the server's own: the scans in memory, how one is opened, and the
    allowed_roots check. Everything here only reads, so a viewer may call all of it except /api/folders."""
    api = APIRouter()
    history = History(runs_dir, demo_dir, uploads_dir)

    def running() -> list[dict]:
        return [{"id": r.id, "at": run_time(r.id), "source": describe_source(r.state, demo_dir, uploads_dir)}
                for r in list(live_runs.values()) if not r.done]

    def view_of(run_id: str) -> View:
        run = get_run(run_id)
        if not run.done:
            raise HTTPException(409, "This scan is still running")
        mark = (id(run.state), len(run.state.get("changes") or []))
        cached = getattr(run, "_view", None)
        if cached is None or cached[0] != mark:
            cached = run._view = (mark, View(run.state))
        return cached[1]

    def page(rows: list, offset: int, limit: int) -> dict:
        offset, limit = max(0, offset), min(max(1, limit), 1000)
        return {"total": len(rows), "offset": offset, "rows": rows[offset:offset + limit]}

    @api.get("/api/overview")
    def overview():
        """The home page: each folder's latest scan, what newly broke and still waits, the documents and fixes worth seeing."""
        digests = history.all()
        libs = libraries(digests)
        shown = {lib["id"] for lib in libs}
        where = {lib["latest"]["id"]: lib["name"] for lib in libs}
        new = [{**row, "run_id": lib["latest"]["id"], "library": lib["name"]}
               for lib in libs for row in (lib["latest"]["since"] or {}).get("links", []) if not row["state"]]
        docs = [{**row, "run_id": lib["latest"]["id"], "library": lib["name"]}
                for lib in libs for row in lib["latest"]["worst"]]
        docs.sort(key=lambda r: (-r["open"], -r["hand"]))
        fixes = [{**m, "run_id": d["id"], "library": where.get(d["id"]) or d["source"]["name"]}
                 for d in digests if d["source"]["id"] in shown for m in d["made"]]
        fixes.sort(key=lambda m: m["at"], reverse=True)
        return {"libraries": libs, "running": running(), "scans": len(digests), "new": new[:NEW_LINKS_KEPT],
                "documents": docs[:8], "fixes": fixes[:FIXES_KEPT],
                "fixes_total": sum(d["made_total"] for d in digests if d["source"]["id"] in shown),
                "backed": {who: sum(d["backed"][who] for d in digests if d["source"]["id"] in shown)
                           for who in BACKERS}}

    @api.get("/api/history")
    def scans(library: str = "", offset: int = 0, limit: int = 50):
        """Every scan, newest first, with the choices for the folder filter."""
        digests = history.all()
        names = {}
        for d in digests:
            names.setdefault(d["source"]["id"], {"id": d["source"]["id"], "name": d["source"]["name"],
                                                 "type": d["source"]["type"], "path": d["source"].get("path", "")})
        rows = [{k: v for k, v in d.items() if k not in ("made", "worst", "unread_docs")} for d in digests
                if not library or d["source"]["id"] == library]
        return {**page(rows, offset, limit), "libraries": list(names.values()), "running": running()}

    @api.get("/api/scan/{run_id}")
    def scan(run_id: str):
        run = get_run(run_id)
        if not run.done:
            return {"id": run_id, "at": run_time(run_id), "running": True,
                    "source": describe_source(run.state, demo_dir, uploads_dir)}
        found = next((d for d in history.all() if d["id"] == run_id), None)
        if found is None:
            raise HTTPException(404, "This scan did not finish, so there is nothing to show")
        error = next((e["data"].get("message", "") for e in run.events if e["kind"] == "error"), "")
        return {**found, "running": False, "copies": len(fixed_files(run.dir)), "error": error,
                "reports": [n for n in ("link_report.xlsx", "all_links.csv", "change_log.csv", "replace_log.csv")
                            if (run.dir / n).exists()]}

    @api.get("/api/scan/{run_id}/fixes")
    def fixes(run_id: str):
        return {"rows": view_of(run_id).fixes()}

    @api.get("/api/scan/{run_id}/link")
    def link(run_id: str, link: str):
        """`link` is the link's key, as the lists give it."""
        return view_of(run_id).link(link)

    @api.get("/api/scan/{run_id}/links")
    def links(run_id: str, show: str = "", q: str = "", doc: str = "", offset: int = 0, limit: int = 100):
        """show: ok | broken | wrong | unknown | new | fixed (empty = all). q: part of the text, address or file name."""
        view = view_of(run_id)
        keys = list(view.results)
        if doc:
            keys = [k for k in keys if doc in view.doc_names(k)]
        if q.strip():
            needle = q.strip().lower()
            keys = [k for k in keys if needle in k.lower() or needle in view.text(k).lower()
                    or any(needle in n.lower() for n in view.doc_names(k))]
        fresh = history.newly_broken(run_id)
        rows = [view.link_row(k) for k in keys]
        for r in rows:
            r["new"] = r["key"] in fresh
        counts = {"all": len(rows), "new": sum(r["new"] for r in rows), "fixed": sum(r["state"] == "fixed" for r in rows)}
        counts.update({g: sum(r["group"] == g for r in rows) for g in GROUPS})
        if show == "new":
            rows = [r for r in rows if r["new"]]
        elif show == "fixed":
            rows = [r for r in rows if r["state"] == "fixed"]
        elif show:
            rows = [r for r in rows if r["group"] == show]
        order = {"broken": 0, "wrong": 1, "unknown": 2, "ok": 3}
        rows.sort(key=lambda r: (order.get(r["group"], 2), -r["places"], r["url"]))
        return {**page(rows, offset, limit), "counts": counts}

    @api.get("/api/scan/{run_id}/documents")
    def documents(run_id: str, show: str = "", q: str = "", offset: int = 0, limit: int = 100):
        """show: fix (something is left to do in it) | unread (could not be opened). q: part of the path or title."""
        rows = view_of(run_id).doc_rows()
        if q.strip():
            rows = [r for r in rows if q.strip().lower() in r["doc"].lower() or q.strip().lower() in r["title"].lower()]
        parts = {"fix": [r for r in rows if r["open"] or r["hand"]], "unread": [r for r in rows if r["error"]]}
        return {**page(parts.get(show, rows), offset, limit),
                "counts": {"all": len(rows), **{k: len(v) for k, v in parts.items()}}}

    @api.get("/api/scan/{run_id}/changes")
    def changes(run_id: str, limit: int = 200):
        """What was done after approval: the links that were fixed, and the places left for a person."""
        view = view_of(run_id)
        return {"made": page(view.made(), 0, limit), "byhand": page(view.left_by_hand(), 0, limit)}

    @api.get("/api/scan/{run_id}/copies.zip")
    def copies(run_id: str):
        """All corrected copies in one file, with their folders."""
        run, view = get_run(run_id), view_of(run_id)
        # Google's own formats are fixed in place; their copy here is only a plain version made for scanning
        google = {fixed_name(Path(view._local(p))).as_posix() for p, d in view.docs.items() if d.get("native")}
        names = [n for n in fixed_files(run.dir) if n not in google]
        if not names:
            raise HTTPException(404, "There are no corrected copies yet")
        fd, tmp = tempfile.mkstemp(suffix=".zip")
        os.close(fd)
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for n in names:
                z.write(run.dir / "fixed" / n, n)
        return FileResponse(tmp, filename=f"corrected-copies-{run_id[:8]}.zip", media_type="application/zip",
                            background=BackgroundTask(os.unlink, tmp))

    @api.get("/api/folders")
    def folders(request: Request, path: str = ""):
        """The folder picker, for people who may start a scan. It opens the folders in allowed_roots; where there are
        none, everything on a laptop, and on a server only for an admin."""
        roots = [Path(r) for r in settings.get("allowed_roots") or []]
        who = getattr(request.state, "who", None)          # the signed-in person, once logins are in use
        if who is not None and not who.may("scan"):
            raise HTTPException(403, "Your role can read reports but not start scans")
        if not roots and not (who.may("manage") if who is not None else not shared):
            raise HTTPException(403, "No folders are open for browsing here yet. Type the folder's path instead, or ask "
                                     "an admin to add it to allowed_roots in settings.json.")
        if not path:
            return {"path": "", "parent": None, "documents": 0,
                    "folders": [{"name": str(p) if roots else (p.name or str(p)), "path": str(p)}
                                for p in (roots or start_places())]}
        here = Path(path).expanduser()
        if not folder_allowed(here):
            raise HTTPException(403, "This folder is outside the folders LinkGuard may read")
        if not _is_dir(here):
            raise HTTPException(404, "There is no folder at this address")
        here = here.resolve()
        up = here.parent
        parent = str(up) if up != here and folder_allowed(up) else ""
        return {"path": str(here), "parent": parent, **list_folder(here)}

    return api
