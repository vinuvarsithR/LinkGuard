"""Hand-set rule score vs the trained verifier, on the TEST sites.

Rule score (the current app):  40*TF-IDF text + 20*title + 15*same site + 15*source + 10*fresh
  -> suggest at >= 60, auto when text >= 0.9 and title >= 0.9 (the app's "rule-certain" test)
Trained verifier: probability, with the thresholds chosen on validation (models/verifier/linkguard.json)

    python training/evaluate_verifier.py --data data/datasets --model models/verifier
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from common import ROOT, read_jsonl, save_json, log
from metrics import binary_metrics, roc_auc, ece
from pipeline.check import title_sim, text_sim


def rule_score(r) -> tuple[float, bool]:
    ts, tt = text_sim(r["a_text"], r["b_text"]), title_sim(r["a_title"], r["b_title"])
    # same site for every pair here; source prior 0.6 (search result), fresh = 1
    score = 40 * ts + 20 * tt + 15 + 15 * 0.6 + 10
    return score, (ts >= 0.9 and tt >= 0.9)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data" / "datasets"))
    ap.add_argument("--split", default="test")
    ap.add_argument("--model", default=str(ROOT / "models" / "verifier"))
    ap.add_argument("--out", default=str(ROOT / "results" / "verifier.json"))
    a = ap.parse_args()

    rows = read_jsonl(Path(a.data) / f"verifier_{a.split}.jsonl")
    y = [r["label"] for r in rows]
    log(f"{len(rows)} {a.split} pairs ({sum(y)} same, {len(y) - sum(y)} different)")

    rs = [rule_score(r) for r in rows]
    rule_p = [s / 100 for s, _ in rs]
    res = {"rules": {"roc_auc": roc_auc(rule_p, y),
                     "suggest (score >= 60)": binary_metrics(rule_p, y, 0.60),
                     "auto (rule-certain)": binary_metrics([1.0 if c else 0.0 for _, c in rs], y, 0.5)}}

    if Path(a.model).exists():
        from pipeline.models import Verifier
        v = Verifier(Path(a.model))
        probs = []
        for r in rows:
            probs += v.prob_same((r["a_title"], r["a_text"]), [(r["b_title"], r["b_text"])])
        res["trained verifier"] = {"roc_auc": roc_auc(probs, y), "ece": ece(probs, y),
                                   f"suggest (p >= {v.suggest_threshold})": binary_metrics(probs, y, v.suggest_threshold),
                                   f"auto (p >= {v.auto_threshold})": binary_metrics(probs, y, v.auto_threshold)}
        # where does each method go wrong? accuracy per kind of pair
        by_kind = defaultdict(lambda: {"n": 0, "rules": 0, "model": 0})
        for r, (s, _), p in zip(rows, rs, probs):
            k = by_kind[r["kind"]]
            k["n"] += 1
            k["rules"] += int((s >= 60) == bool(r["label"]))
            k["model"] += int((p >= v.suggest_threshold) == bool(r["label"]))
        res["accuracy_by_pair_kind"] = {k: {"pairs": d["n"], "rules": round(d["rules"] / d["n"], 3),
                                            "model": round(d["model"] / d["n"], 3)} for k, d in by_kind.items()}
    save_json(a.out, res)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
