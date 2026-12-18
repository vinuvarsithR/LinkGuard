"""Runs the whole pipeline and emits live events for the UI."""
from __future__ import annotations

import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .extract import crawl
from .check import Checker, classify, LABELS
from .remedy import remediate, decide
from .writeback import write_report, apply_changes

STAGES = ["extract", "detect", "replace", "verify", "writeback", "review"]


class Run:
    def __init__(self, run_id: str, folder: Path, out_root: Path, checker_kwargs: dict, workers: int = 8):
        self.id = run_id
        self.folder = Path(folder)
        self.dir = out_root / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.checker = Checker(**checker_kwargs)
        self.workers = workers
        self.events: list[dict] = []
        self.cond = threading.Condition()
        self.done = False
        self.state = {"id": run_id, "folder": str(folder), "documents": [], "occurrences": [],
                      "results": {}, "remedies": {}, "counts": {}, "summary": {}, "changes": []}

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
            import traceback
            traceback.print_exc()
            self.emit("error", {"message": f"{type(e).__name__}: {e}"})
        finally:
            self.done = True
            self.save()
            self.emit("done", {})

    def _pipeline(self):
        st = self.state
        t0 = time.time()

        # 1. extract
        models = self.checker.models
        st["setup"] = {"models": models.status if models else {}, "private": self.checker.private,
                       "snapshots": self.checker.snapshots.count() if self.checker.snapshots is not None else 0}
        self.emit("setup", st["setup"])
        self.emit("stage", {"stage": "extract", "status": "running"})
        doc_dates = {}
        for doc in crawl(self.folder):
            st["documents"].append(doc.to_dict())
            self.emit("document", doc.to_dict())
            for occ in doc.links:
                d = occ.to_dict()
                d["id"] = len(st["occurrences"])
                st["occurrences"].append(d)
                st["counts"][d["key"]] = st["counts"].get(d["key"], 0) + 1
                doc_dates.setdefault(d["key"], doc.doc_date)
                self.emit("link", d)
                time.sleep(0.03)  # lets the UI animate; negligible for real runs
        uniq = {}
        for o in st["occurrences"]:
            uniq.setdefault(o["key"], o)
        self.emit("stage", {"stage": "extract", "status": "done",
                            "documents": len(st["documents"]), "links": len(st["occurrences"]), "unique": len(uniq)})

        # 2. detect
        self.emit("stage", {"stage": "detect", "status": "running"})

        def check_one(o):
            doc_dir = str(Path(o["doc_path"]).parent)
            return classify(self.checker, o["key"], o["url"], o["link_type"], doc_dir, doc_dates.get(o["key"], ""))

        with ThreadPoolExecutor(self.workers) as ex:
            futs = {ex.submit(check_one, o): k for k, o in uniq.items()}
            for f in as_completed(futs):
                r = f.result().to_dict()
                st["results"][r["key"]] = r
                self.emit("checked", r)
        groups = {}
        for r in st["results"].values():
            groups[r["group"]] = groups.get(r["group"], 0) + 1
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

        from .check import CheckResult

        def fix_one(r):
            cr = CheckResult(**r)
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
                         **st["setup"]}
        write_report(self.dir, st)
        self.emit("summary", st["summary"])

    # ------------------------------------------------------------ apply
    def apply(self, approvals: list[dict], reviewer: str = "reviewer") -> list[dict]:
        """approvals: [{key, url}] -> write fixed copies for every occurrence of each key."""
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
                items.append({
                    "doc_path": o["doc_path"], "old_raw": o["raw_url"], "new_url": new, "key": key,
                    "clickable": o["clickable"], "location": o["location"],
                    "source": cand.get("source_name", "manual"), "score": cand.get("score", ""),
                    "bucket": cand.get("bucket", "MANUAL"), "reviewer": reviewer,
                    "evidence": f"title {cand.get('title_sim', '')} / text {cand.get('text_sim', '')}; "
                                + "; ".join(cand.get("reasons", [])),
                })
        log = apply_changes(self.dir, items)
        st["changes"].extend(log)
        for row in log:
            self.emit("change", row)
        self.emit("stage", {"stage": "writeback", "status": "done", "changes": len(log)})
        self.emit("stage", {"stage": "review", "status": "done"})
        self.save()
        return log

    def save(self):
        (self.dir / "results.json").write_text(json.dumps(self.state, indent=1, default=str), encoding="utf-8")
