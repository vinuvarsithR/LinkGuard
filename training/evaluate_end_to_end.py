"""The real-world test: LinkGuard with and without the trained models on hand-labelled links.

Input: a CSV that the team builds by hand (300-500 real links from real documents):
    url, gold, correct_replacement, doc_date, anchor, context
      gold                ok | broken | wrong | unknown   (what a careful person found)
      correct_replacement the right new address if one exists (else empty)
      doc_date            YYYYMMDD of the document (optional), anchor/context (optional)

    python training/evaluate_end_to_end.py --links labels/real_links.csv --models models
Runs on the laptop (needs internet for the live links). Writes results/end_to_end.json.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from common import ROOT, save_json, log
from metrics import per_class
from pipeline.check import Checker, classify
from pipeline.models import Models
from pipeline.remedy import remediate
from pipeline.snapshots import SnapshotStore

GROUPS = ["ok", "broken", "wrong", "unknown"]


def norm(u: str) -> str:
    return (u or "").strip().rstrip("/").replace("https://", "http://").replace("://www.", "://")


def run(rows, models, store, private, wayback):
    kw = {"wayback_base": wayback, "wayback_web": wayback} if wayback else {}
    ck = Checker(timeout_read=12.0, retries=1, models=models, snapshots=store, private=private, **kw)
    index = None
    if store is not None and store.count():
        from pipeline.index import RepoIndex
        index = RepoIndex(store.all_pages(), retriever=models.retriever if models else None)
    pred, fixes = [], []
    for i, r in enumerate(rows, 1):
        res = classify(ck, r["url"], r["url"], "web", doc_date=r.get("doc_date", ""))
        pred.append(res.group)
        top = None
        if res.group in ("broken", "wrong"):
            cands = remediate(ck, res, r.get("doc_date", ""), Path("."), context={
                "anchor": r.get("anchor", ""), "context": r.get("context", "")}, index=index)
            live = [c for c in cands if c.source != "wayback" and c.bucket in ("AUTO", "SUGGEST")]
            top = live[0] if live else None
        fixes.append({"url": r["url"], "pred": res.group, "label": res.label,
                      "fix": top.url if top else "", "bucket": top.bucket if top else "",
                      "unverified": bool(top and top.unverified),
                      "verified_fix": next((c.url for c in live if not c.unverified), "") if top else ""})
        if i % 20 == 0:
            log(f"  {i}/{len(rows)}")
    return pred, fixes


def fix_scores(rows, fixes):
    want = [(r, f) for r, f in zip(rows, fixes) if r.get("correct_replacement")]
    right = sum(1 for r, f in want if f["fix"] and norm(f["fix"]) == norm(r["correct_replacement"]))
    auto = [(r, f) for r, f in want if f["bucket"] == "AUTO"]
    auto_right = sum(1 for r, f in auto if norm(f["fix"]) == norm(r["correct_replacement"]))
    right_verified = sum(1 for r, f in want if f.get("verified_fix") and
                         norm(f["verified_fix"]) == norm(r["correct_replacement"]))
    unver = [(r, f) for r, f in want if f.get("unverified")]
    return {"links_with_known_fix": len(want), "correct_live_fix_offered": right,
            "correct_verified_fix_offered": right_verified,
            "top_offer_unverified": len(unver),
            "top_offer_unverified_correct": sum(1 for r, f in unver if norm(f["fix"]) == norm(r["correct_replacement"])),
            "fix_rate": round(right / len(want), 4) if want else None,
            "auto_fixes": len(auto), "auto_fix_precision": round(auto_right / len(auto), 4) if auto else None}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--links", required=True)
    ap.add_argument("--models", default=str(ROOT / "models"))
    ap.add_argument("--store", default="", help="snapshot store to use as the reference (optional)")
    ap.add_argument("--store-from-raw", default="", help="build the store from data/raw/*/pages.jsonl into this file "
                    "(each collected site acts as the organisation's own saved pages)")
    ap.add_argument("--private", action="store_true", help="no archive.org at all")
    ap.add_argument("--wayback", default="", help="archive service base (testing only, e.g. http://localhost:8765)")
    ap.add_argument("--out", default=str(ROOT / "results" / "end_to_end.json"))
    a = ap.parse_args()
    with open(a.links, encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("url")]
    gold = [r["gold"].strip().lower() for r in rows]
    store = SnapshotStore(a.store) if a.store else None
    if a.store_from_raw:
        store = SnapshotStore(a.store_from_raw)
        if not store.count():
            for f in sorted((ROOT / "data" / "raw").glob("*/pages.jsonl")):
                for line in open(f, encoding="utf-8"):
                    pg = json.loads(line)
                    if pg.get("status") == 200:
                        store.save(pg.get("final_url") or pg["url"], pg.get("title", ""), pg.get("text", ""),
                                   200, pg.get("fetched_at", ""))
        log(f"snapshot store: {store.count()} pages")
    out = {"links": len(rows), "private": a.private}
    for name, models in (("rules only", None), ("with trained models", Models(a.models))):
        if models is not None and not models.any:
            log("no trained models found; skipping the second run")
            continue
        log(f"run: {name}")
        pred, fixes = run(rows, models, store, a.private, a.wayback)
        out[name] = {"detection": per_class(pred, gold, GROUPS), "repair": fix_scores(rows, fixes)}
        for col in ("split", "pool"):          # breakdowns, when the sheet has these columns
            vals = sorted({r.get(col, "") for r in rows} - {""})
            for v in vals:
                idx = [i for i, r in enumerate(rows) if r.get(col) == v]
                out[name][f"{col}={v}"] = {
                    "links": len(idx),
                    "detection": per_class([pred[i] for i in idx], [gold[i] for i in idx], GROUPS),
                    "repair": fix_scores([rows[i] for i in idx], [fixes[i] for i in idx])}
        save_json(Path(a.out).with_suffix(f".{name.split()[0]}.details.json"), fixes)
    save_json(a.out, out)
    print(json.dumps({k: v["repair"] if isinstance(v, dict) and "repair" in v else v for k, v in out.items()}, indent=1))


if __name__ == "__main__":
    main()
