"""Follow-up analysis after the first training run (20 Dec 2026).

Two questions the main evaluation scripts raised:

1. Verifier: on the test sites the trained verifier alone was far less precise than on validation.
   Which DECISION POLICY (rules, model, or both together) keeps AUTO precision high on unseen sites?
2. Retrieval: hybrid BM25 + E5 (plain RRF) scored below fine-tuned E5 alone.
   Does a smaller BM25 weight in the fusion help? The weight is chosen on VALIDATION, then reported on TEST.

    python training/analyze_decisions.py --data data/datasets --verifier models/verifier --retriever models/retriever
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from common import ROOT, read_jsonl, save_json, log
from metrics import binary_metrics, retrieval_metrics
from evaluate_verifier import rule_score


def policy_metrics(auto: list[bool], suggest: list[bool], y: list[int]) -> dict:
    return {"auto": binary_metrics([1.0 if a else 0.0 for a in auto], y, 0.5),
            "suggest_or_auto": binary_metrics([1.0 if (a or s) else 0.0 for a, s in zip(auto, suggest)], y, 0.5)}


def verifier_policies(data: Path, split: str, model: Path) -> dict:
    from pipeline.models import Verifier
    rows = read_jsonl(data / f"verifier_{split}.jsonl")
    y = [r["label"] for r in rows]
    v = Verifier(model)
    probs = []
    for r in rows:
        probs += v.prob_same((r["a_title"], r["a_text"]), [(r["b_title"], r["b_text"])])
    rs = [rule_score(r) for r in rows]
    score = [s for s, _ in rs]
    certain = [c for _, c in rs]
    ps, pa = v.suggest_threshold, v.auto_threshold
    out = {
        "pairs": len(rows), "same": sum(y),
        "A rules only": policy_metrics(certain, [s >= 60 for s in score], y),
        "B model as wired in the app (auto: p>=auto OR (rule-certain AND p>=suggest))":
            policy_metrics([p >= pa or (c and p >= ps) for p, c in zip(probs, certain)], [p >= ps for p in probs], y),
        "C both must agree (auto: rule-certain AND p>=suggest; suggest: score>=60 AND p>=suggest)":
            policy_metrics([c and p >= ps for p, c in zip(probs, certain)],
                           [s >= 60 and p >= ps for s, p in zip(score, probs)], y),
    }
    return out


def retrieval_weights(data: Path, model: Path, device: str) -> dict:
    from pipeline.index import RepoIndex
    from pipeline.models import Retriever
    corpus = read_jsonl(data / "corpus.jsonl")
    pages_by_site = defaultdict(list)
    for c in corpus:
        pages_by_site[c["site"]].append((c["id"], c["title"], c["text"]))
    tuned = Retriever(str(model), device=device)
    weights = [0.0, 0.1, 0.25, 0.5, 1.0]
    res = {}
    for split in ("val", "test"):
        queries = read_jsonl(data / f"retrieval_{split}.jsonl")
        ranked = {w: [] for w in weights}
        gold = []
        for site in sorted({q["site"] for q in queries}):
            idx = RepoIndex(pages_by_site[site], retriever=tuned)
            for q in (q for q in queries if q["site"] == site):
                gold.append(q["pos_id"])
                bm = idx.search(q["query"], 100, mode="bm25", depth=100)
                e5 = idx.search(q["query"], 100, mode="e5", depth=100)
                bm_rank = {h["url"]: i for i, h in enumerate(bm)}
                e5_rank = {h["url"]: i for i, h in enumerate(e5)}
                for w in weights:
                    sc = defaultdict(float)
                    for u, r in e5_rank.items():
                        sc[u] += 1.0 / (60 + r + 1)
                    for u, r in bm_rank.items():
                        sc[u] += w / (60 + r + 1)
                    ranked[w].append([u for u, _ in sorted(sc.items(), key=lambda x: -x[1])[:10]])
        res[split] = {f"bm25_weight={w}": retrieval_metrics(ranked[w], gold) for w in weights}
        log(f"retrieval {split}: done ({len(gold)} queries)")
    best = max(weights, key=lambda w: res["val"][f"bm25_weight={w}"]["mrr@10"])
    res["chosen_on_val"] = best
    res["test_at_chosen"] = res["test"][f"bm25_weight={best}"]
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data" / "datasets"))
    ap.add_argument("--verifier", default=str(ROOT / "models" / "verifier"))
    ap.add_argument("--retriever", default=str(ROOT / "models" / "retriever"))
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--out", default=str(ROOT / "results" / "decisions.json"))
    a = ap.parse_args()
    data = Path(a.data)
    res = {"verifier": {s: verifier_policies(data, s, Path(a.verifier)) for s in ("val", "test")},
           "retrieval": retrieval_weights(data, Path(a.retriever), a.device)}
    save_json(a.out, res)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
