"""Runs the whole pipeline and emits live events for the UI."""
from __future__ import annotations

import json
import queue
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .extract import crawl
from .check import Checker, CheckResult, classify, LABELS
from .remedy import remediate, decide, forget_files
from .writeback import write_report, apply_changes
from .check import local_path, local_target, share_host

STAGES = ["extract", "detect", "replace", "verify", "writeback", "review"]

# answers that may only mean "bad moment": a scheduled scan looks at these links a second time before it believes them
SECOND_LOOK = {"TIMEOUT", "CONNECTION_FAILURE", "DNS_FAILURE", "SERVER_ERROR", "OFFLINE"}


class Run:
    def __init__(self, run_id: str, folder: Path, out_root: Path, checker_kwargs: dict, workers: int = 8,
                 linkdb=None, extract_workers: int = 1, animate: bool = False, verbose_limit: int = 3000,
                 info: dict | None = None, prepare=None, describe=None, second_look: float = 0.0,
                 check_age: float | None = None, remedy_age: float | None = None):
        """linkdb: pipeline.linkdb.LinkDB to reuse work between scans (or None).
        extract_workers: processes used to read files. animate: slow the link list down for the demo UI.
        verbose_limit: above this many links, per-link events are replaced by progress events
        (a browser cannot usefully show 100k rows arriving one by one).
        info: facts to keep with the results, such as {"source": ..., "started_by": ...}.
        prepare: called with this run before the first file is read (fetches a connected library into `folder`).
        describe: document -> extra fields for the report (its web address and path in that library).
        second_look: seconds to wait before checking links that did not answer once more (scheduled scans).
        check_age: reuse answers from other scans only up to this many seconds old (None: linkdb's own limit, a day.
        That is wrong for a daily scan, which would find yesterday's answers just young enough and check nothing).
        remedy_age: the same for replacements found earlier; given, they are also reused after a new check."""
        self.id = run_id
        self.linkdb = linkdb
        self.extract_workers = extract_workers
        self.animate = animate
        self.verbose_limit = verbose_limit
        self.folder = Path(folder)
        self.dir = out_root / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.checker = Checker(**checker_kwargs)
        self.workers = workers
        self.events: list[dict] = []
        self.cond = threading.Condition()
        self.done = False
        self.prepare, self.describe, self.second_look = prepare, describe, second_look
        self.check_age, self.remedy_age = check_age, remedy_age
        self.originals_in = None    # set for a connected library: puts fixes back there instead of on this disk
        self.writing = threading.RLock()     # two reviewers approving at the same moment: one after the other
        self.state = {"id": run_id, "folder": str(folder), "documents": [], "occurrences": [],
                      "results": {}, "remedies": {}, "counts": {}, "summary": {}, "changes": [], **(info or {})}

    def local_key(self, o: dict) -> str:
        """One key per target FILE, not per spelling: "setup.md" in a/ and in b/ are different links, and
        "form.md" in docs/ and "../form.md" in docs/sub/ are the same one. The key is the target's path relative
        to the scanned folder (fragment and query cut off); targets outside the folder keep their full path."""
        import os
        if share_host(o["url"]):
            return "file:" + local_path(o["url"]).split("#")[0].split("?")[0].replace("\\", "/")
        target = local_target(o["url"], str(Path(o["doc_path"]).parent), self.checker.scope)
        full = Path(os.path.normpath(os.path.abspath(target)))
        try:
            rel = full.relative_to(Path(os.path.abspath(self.folder)))
            return "file:" + rel.as_posix()
        except ValueError:
            return "file:" + full.as_posix()

    # ------------------------------------------------------------ events
    def emit(self, kind: str, data: dict | None = None):
        with self.cond:
            self.events.append({"i": len(self.events), "t": round(time.time(), 2), "kind": kind, "data": data or {}})
            self.cond.notify_all()

    def wait_events(self, start: int, timeout: float = 15.0):
        with self.cond:
            if len(self.events) <= start and not self.done:
                self.cond.wait(timeout)
            return self.events[start:], self.done

    # ------------------------------------------------------------ pipeline
    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            self._pipeline()
        except Exception as e:
            message = getattr(e, "detail", "")      # a sentence written for people (team.common.Problem)
            if not message:
                traceback.print_exc()
                message = f"{type(e).__name__}: {e}"
            self.state["error"] = message
            self.emit("error", {"message": message})
        finally:
            try:
                self.save()
            finally:
                with self.cond:     # together, so nobody sees "done" without its event or before the results are saved
                    self.done = True
                    self.emit("done", {})

    def _pipeline(self):
        st = self.state
        t0 = time.time()

        # 1. extract
        models = self.checker.models
        st["setup"] = {"models": models.status if models else {}, "private": self.checker.private,
                       "snapshots": self.checker.snapshots.count() if self.checker.snapshots is not None else 0}
        self.emit("setup", st["setup"])
        if self.prepare is not None:
            self.prepare(self)
        self.emit("stage", {"stage": "extract", "status": "running"})
        forget_files(self.folder)
        doc_dates = {}
        cached_docs = 0
        for doc in crawl(self.folder, cache=self.linkdb, workers=self.extract_workers):
            about = doc.to_dict()
            if self.describe is not None:
                about.update(self.describe(doc))
            st["documents"].append(about)
            quiet = len(st["occurrences"]) >= self.verbose_limit
            if not quiet:
                self.emit("document", about)
            elif len(st["documents"]) % 200 == 0:
                self.emit("progress", {"stage": "extract", "done": len(st["documents"]), "total": 0})
            for occ in doc.links:
                d = occ.to_dict()
                d["doc_name"] = about["name"]
                if d["link_type"] == "local_file":
                    d["key"] = self.local_key(d)
                d["id"] = len(st["occurrences"])
                st["occurrences"].append(d)
                st["counts"][d["key"]] = st["counts"].get(d["key"], 0) + 1
                doc_dates.setdefault(d["key"], doc.doc_date)
                if len(st["occurrences"]) <= self.verbose_limit:
                    self.emit("link", d)
                    if self.animate:
                        time.sleep(0.03)  # demo only: lets the UI animate
        uniq = {}
        for o in st["occurrences"]:
            uniq.setdefault(o["key"], o)
        self.emit("stage", {"stage": "extract", "status": "done",
                            "documents": len(st["documents"]), "links": len(st["occurrences"]), "unique": len(uniq)})

        # 2. detect
        self.emit("stage", {"stage": "detect", "status": "running"})

        def shared(o) -> bool:
            """May other scans use this answer? Not for local links: they depend on the document's folder. Not for links
            into a connected library either: asking it again is quick, and a document may have moved a minute ago."""
            return (self.linkdb is not None and o.get("link_type") == "web"
                    and not self.checker.library_of(o["url"]))

        def check_one(o):
            if shared(o):
                hit = self.linkdb.get_check(o["key"], self.check_age)
                if hit is not None:
                    return hit
            doc_dir = str(Path(o["doc_path"]).parent)
            try:
                r = classify(self.checker, o["key"], o["url"], o["link_type"], doc_dir, doc_dates.get(o["key"], "")).to_dict()
            except Exception as e:       # never let one link stop the run
                traceback.print_exc()
                return CheckResult(key=o["key"], url=o["url"], label="NOT_CHECKED", name=LABELS["NOT_CHECKED"][0],
                                   group="unknown", confidence="n/a",
                                   rule=f"could not be checked ({type(e).__name__})").to_dict()
            if shared(o):
                self.linkdb.put_check(o["key"], r)
            return r

        reused = 0
        with ThreadPoolExecutor(self.workers) as ex:
            futs = {ex.submit(check_one, o): k for k, o in uniq.items()}
            for n, f in enumerate(as_completed(futs), start=1):
                r = f.result()
                reused += "cached_at" in r
                st["results"][r["key"]] = r
                if len(uniq) <= self.verbose_limit:
                    self.emit("checked", r)
                elif n % 200 == 0:
                    self.emit("progress", {"stage": "detect", "done": n, "total": len(uniq)})
        if self.second_look > 0:
            again = [uniq[k] for k, r in st["results"].items() if r["label"] in SECOND_LOOK]
            if again:
                self.emit("stage", {"stage": "detect", "status": "running", "second_look": len(again),
                                    "wait_seconds": self.second_look})
                time.sleep(self.second_look)
                for o in again:
                    self.checker.forget(o["url"])
                with ThreadPoolExecutor(self.workers) as ex:
                    for r in ex.map(check_one, again):
                        st["results"][r["key"]] = r
                        if len(uniq) <= self.verbose_limit:
                            self.emit("checked", r)
        if self.checker.offline_seen:
            off = sum(1 for r in st["results"].values() if r["label"] == "OFFLINE")
            self.emit("network", {"offline_links": off,
                                  "message": f"The internet connection dropped during the scan. {off} links could "
                                             "not be checked and were NOT marked broken; scan again to check them."
                                  if off else "The internet connection dropped briefly; LinkGuard waited for it."})
        groups = {}
        for r in st["results"].values():
            groups[r["group"]] = groups.get(r["group"], 0) + 1
        newly_broken = 0
        if self.linkdb is not None:
            for k, r in st["results"].items():
                prev = self.linkdb.previous_group(k, self.id)
                r["new_problem"] = r["group"] in ("broken", "wrong") and prev in ("ok", None)
                newly_broken += r["new_problem"] and prev == "ok"
            self.linkdb.record(self.id, st["results"])
            for k, r in st["results"].items():
                if r["group"] in ("broken", "wrong"):
                    since = self.linkdb.broken_since(k)
                    r["problem_since"] = time.strftime("%Y-%m-%d", time.localtime(since)) if since else ""
        self.emit("stage", {"stage": "detect", "status": "done", "groups": groups})

        # search index over our own saved pages (BM25 + E5 if the retriever model is on)
        index = None
        snaps = self.checker.snapshots
        if snaps is not None and snaps.count():
            try:
                from .index import RepoIndex
                models = self.checker.models
                index = RepoIndex(snaps.all_pages(), retriever=models.retriever if models else None,
                                  cache_dir=self.dir.parent.parent / "index_cache")
                self.emit("index", {"pages": len(index), "e5": index.emb is not None})
            except ImportError:
                index = None
        doc_titles = {d["path"]: d.get("title") or d["name"] for d in st["documents"]}

        # 3+4. replace + verify
        todo = [r for r in st["results"].values()
                if r["group"] in ("broken", "wrong") or r["label"] == "REDIRECT_OK"]
        todo = [r for r in todo if r["label"] not in ("INVALID_URL",)]
        self.emit("stage", {"stage": "replace", "status": "running", "count": len(todo)})
        self.emit("stage", {"stage": "verify", "status": "running"})

        def fix_one(r):
            keep = shared(uniq.get(r["key"], {}))
            if keep and ("cached_at" in r or self.remedy_age is not None):
                hit = self.linkdb.get_remedy(r["key"], r["label"], self.remedy_age)
                if hit is not None:
                    return r["key"], hit
            try:
                key, cands = _fix(r)
            except Exception:            # never let one link stop the run: this one is left to a person
                traceback.print_exc()
                return r["key"], []
            if keep:
                self.linkdb.put_remedy(key, r["label"], cands)
            return key, cands

        def _fix(r):
            import dataclasses
            fields = {f.name for f in dataclasses.fields(CheckResult)}
            cr = CheckResult(**{k: v for k, v in r.items() if k in fields})
            self.emit("searching", {"key": r["key"]})
            o = uniq.get(r["key"], {})
            ctx = {"anchor": o.get("anchor_text", ""), "context": o.get("context", ""),
                   "doc_title": doc_titles.get(o.get("doc_path", ""), "")}
            cands = remediate(self.checker, cr, doc_dates.get(r["key"], ""), self.folder, emit=self.emit,
                              context=ctx, index=index)
            return r["key"], [c.to_dict() for c in cands]

        with ThreadPoolExecutor(self.workers) as ex:
            for n, f in enumerate(as_completed([ex.submit(fix_one, r) for r in todo]), start=1):
                key, cands = f.result()
                self.emit("progress", {"stage": "replace", "done": n, "total": len(todo)})
                rem = {"key": key, "candidates": cands, "decision": cands[0]["bucket"] if cands else "MANUAL"}
                st["remedies"][key] = rem
                self.emit("remedy", rem)
        buckets = {}
        for rem in st["remedies"].values():
            buckets[rem["decision"]] = buckets.get(rem["decision"], 0) + 1
        self.emit("stage", {"stage": "replace", "status": "done"})
        self.emit("stage", {"stage": "verify", "status": "done", "buckets": buckets})

        # 5/6 wait for the reviewer
        self.emit("stage", {"stage": "review", "status": "waiting"})
        st["summary"] = {"documents": len(st["documents"]), "links": len(st["occurrences"]),
                         "unique": len(uniq), "groups": groups, "buckets": buckets,
                         "seconds": round(time.time() - t0, 1), "search_pages": len(index) if index else 0,
                         "reused_checks": reused, "newly_broken": newly_broken,
                         "offline": sum(1 for r in st["results"].values() if r["label"] == "OFFLINE"),
                         "occurrences_to_fix": sum(st["counts"].get(k, 0) for k in st["remedies"]),
                         **st["setup"]}
        write_report(self.dir, st)
        self.emit("summary", st["summary"])

    # ------------------------------------------------------------ apply
    def apply(self, approvals: list[dict], reviewer: str = "reviewer") -> list[dict]:
        """approvals: [{key, url}] -> write fixed copies for every occurrence of each key."""
        with self.writing:
            return self._apply(approvals, reviewer)

    def _apply(self, approvals: list[dict], reviewer: str) -> list[dict]:
        st = self.state
        self.emit("stage", {"stage": "writeback", "status": "running"})
        items = []
        for a in approvals:
            key, new = a["key"], a["url"]
            rem = st["remedies"].get(key, {})
            cand = next((c for c in rem.get("candidates", []) if c["url"] == new), {})
            for o in st["occurrences"]:
                if o["key"] != key:
                    continue
                target = new
                if cand.get("source") == "local_file":
                    # candidates are relative to the scanned folder; a link must be relative to its own document
                    import os
                    target = os.path.relpath(self.folder / new, Path(o["doc_path"]).parent).replace("\\", "/")
                items.append({
                    "doc_path": o["doc_path"], "old_raw": o["raw_url"], "new_url": target, "key": key,
                    "clickable": o["clickable"], "location": o["location"],
                    "source": cand.get("source_name", "manual"), "score": cand.get("score", ""),
                    "bucket": cand.get("bucket", "MANUAL"), "reviewer": a.get("reviewer") or reviewer,
                    "evidence": f"title {cand.get('title_sim', '')} / text {cand.get('text_sim', '')}; "
                                + "; ".join(cand.get("reasons", [])),
                })
        log = apply_changes(self.dir, items, root=self.folder)
        st["changes"].extend(log)
        for row in log:
            self.emit("change", row)
        self.emit("stage", {"stage": "writeback", "status": "done", "changes": len(log)})
        self.emit("stage", {"stage": "review", "status": "done"})
        self.save()
        return log

    # ------------------------------------------------------------ put fixes into the originals (with undo)
    def _place(self):
        """What puts fixes into the originals: files on this computer, or a connected SharePoint / Drive library.
        Both have overview, replace_originals and undo, and follow the same rules."""
        if self.originals_in is not None:
            return self.originals_in
        if (self.state.get("source") or {}).get("connection_id"):
            raise RuntimeError("This scan is of a connected library. Put its fixes back from the LinkGuard web page.")
        from . import replace
        return replace

    def originals(self) -> list[dict]:
        return self._place().overview(self.dir)

    def replace_originals(self, files: list[str] | None = None, by: str = "reviewer") -> list[dict]:
        with self.writing:
            out = self._place().replace_originals(self.dir, files, by)
        for row in out:
            self.emit("replaced", row)
        return out

    def undo(self, files: list[str] | None = None, by: str = "reviewer", force: bool = False) -> list[dict]:
        with self.writing:
            out = self._place().undo(self.dir, files, by, force)
        for row in out:
            self.emit("undone", row)
        return out

    @classmethod
    def load(cls, run_dir: Path) -> "Run":
        """Re-open a finished scan from its results.json (after a restart, or for the command line)."""
        run_dir = Path(run_dir)
        state = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
        run = cls(run_dir.name, Path(state.get("folder", ".")), run_dir.parent, {"use_wayback": False})
        run.state = state
        run.done = True
        return run

    def save(self):
        (self.dir / "results.json").write_text(json.dumps(self.state, indent=1, default=str), encoding="utf-8")
