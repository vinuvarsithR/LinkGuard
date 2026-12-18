"""Rules vs trained page-state model vs both together, on the TEST sites.

Uses the human labels (page_state_test_human.jsonl, see label_sheet.py) when they exist.
Without them it falls back to the rule labels and says so loudly: on rule labels the
rules are right by definition, so that comparison is only a sanity check.

    python training/evaluate_page_state.py --data data/datasets --model models/page_state
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from common import ROOT, read_jsonl, save_json, log
from metrics import per_class
from make_datasets import rule_page_state

LABELS = ["ok", "not_found", "parked", "login"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data" / "datasets"))
    ap.add_argument("--model", default=str(ROOT / "models" / "page_state"))
    ap.add_argument("--out", default=str(ROOT / "results" / "page_state.json"))
    a = ap.parse_args()

    human = Path(a.data) / "page_state_test_human.jsonl"
    rows = read_jsonl(human) if human.exists() else read_jsonl(Path(a.data) / "page_state_test.jsonl")
    source = "human labels" if human.exists() else "RULE LABELS ONLY (not a fair test; run label_sheet.py)"
    gold = [r["label"] for r in rows]
    log(f"{len(rows)} test pages; gold = {source}")

    rules = [rule_page_state({"title": r["title"], "text": r["text"], "status": 200}) or "ok" for r in rows]
    res = {"gold": source, "rules": per_class(rules, gold, LABELS)}
    if Path(a.model).exists():
        from pipeline.models import PageState
        m = PageState(Path(a.model))
        model = []
        for r in rows:
            p = m.predict(r["title"], r["text"])
            model.append(p["label"] if p["label"] == "ok" or p["prob"] >= m.threshold else "ok")
        both = [ru if ru != "ok" else mo for ru, mo in zip(rules, model)]     # how the app combines them
        res["model"] = per_class(model, gold, LABELS)
        res["rules + model (as in the app)"] = per_class(both, gold, LABELS)
        res["threshold"] = m.threshold
    save_json(a.out, res)
    print(json.dumps({k: (v.get("macro_f1") if isinstance(v, dict) else v) for k, v in res.items()}, indent=1))
    print(f"full per-class results in {a.out}")


if __name__ == "__main__":
    main()
