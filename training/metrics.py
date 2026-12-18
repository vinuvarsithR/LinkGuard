"""Evaluation metrics, used by training (model selection) and by evaluate_*.py (final numbers)."""
from __future__ import annotations

import math


def retrieval_metrics(ranked: list[list[str]], gold: list[str], ks=(1, 5, 10)) -> dict:
    """ranked[i] = ids returned for query i (best first); gold[i] = the one correct id.
    Recall@k, MRR@10 and nDCG@10 with a single relevant item per query."""
    n = max(1, len(gold))
    out = {f"recall@{k}": 0.0 for k in ks}
    mrr = ndcg = 0.0
    for r, g in zip(ranked, gold):
        pos = r.index(g) + 1 if g in r else None
        for k in ks:
            if pos and pos <= k:
                out[f"recall@{k}"] += 1
        if pos and pos <= 10:
            mrr += 1 / pos
            ndcg += 1 / math.log2(pos + 1)        # ideal DCG = 1 for one relevant item
    out = {k: round(v / n, 4) for k, v in out.items()}
    out["mrr@10"] = round(mrr / n, 4)
    out["ndcg@10"] = round(ndcg / n, 4)
    out["queries"] = len(gold)
    return out


def binary_metrics(probs: list[float], labels: list[int], threshold: float) -> dict:
    tp = sum(1 for p, y in zip(probs, labels) if p >= threshold and y == 1)
    fp = sum(1 for p, y in zip(probs, labels) if p >= threshold and y == 0)
    fn = sum(1 for p, y in zip(probs, labels) if p < threshold and y == 1)
    tn = sum(1 for p, y in zip(probs, labels) if p < threshold and y == 0)
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    return {"threshold": round(threshold, 4), "precision": round(prec, 4), "recall": round(rec, 4),
            "f1": round(2 * prec * rec / (prec + rec), 4) if prec + rec else 0.0,
            "accepted": tp + fp, "tp": tp, "fp": fp, "fn": fn, "tn": tn}


def roc_auc(probs: list[float], labels: list[int]) -> float | None:
    pos = [p for p, y in zip(probs, labels) if y == 1]
    neg = [p for p, y in zip(probs, labels) if y == 0]
    if not pos or not neg:
        return None
    wins = 0.0
    for p in pos:
        for q in neg:
            wins += 1.0 if p > q else 0.5 if p == q else 0.0
    return round(wins / (len(pos) * len(neg)), 4)


def ece(probs: list[float], labels: list[int], bins: int = 10) -> float:
    """Expected calibration error: does '80% sure' really mean right 80% of the time?"""
    n = max(1, len(probs))
    total = 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, p in enumerate(probs) if (lo <= p < hi) or (b == bins - 1 and p == 1.0)]
        if not idx:
            continue
        conf = sum(probs[i] for i in idx) / len(idx)
        acc = sum(labels[i] for i in idx) / len(idx)
        total += len(idx) / n * abs(conf - acc)
    return round(total, 4)


def per_class(pred: list[str], gold: list[str], labels: list[str]) -> dict:
    out = {}
    for c in labels:
        tp = sum(1 for p, g in zip(pred, gold) if p == c and g == c)
        fp = sum(1 for p, g in zip(pred, gold) if p == c and g != c)
        fn = sum(1 for p, g in zip(pred, gold) if p != c and g == c)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        out[c] = {"precision": round(prec, 4), "recall": round(rec, 4),
                  "f1": round(2 * prec * rec / (prec + rec), 4) if prec + rec else 0.0, "support": tp + fn}
    out["accuracy"] = round(sum(p == g for p, g in zip(pred, gold)) / max(1, len(gold)), 4)
    f1s = [out[c]["f1"] for c in labels if out[c]["support"]]
    out["macro_f1"] = round(sum(f1s) / max(1, len(f1s)), 4)
    return out


def cohen_kappa(a: list[str], b: list[str]) -> float:
    n = len(a)
    if not n:
        return 0.0
    po = sum(x == y for x, y in zip(a, b)) / n
    cats = set(a) | set(b)
    pe = sum((a.count(c) / n) * (b.count(c) / n) for c in cats)
    return round((po - pe) / (1 - pe), 4) if pe < 1 else 1.0
