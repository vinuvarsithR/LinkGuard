"""Compare the four retrieval systems on the TEST sites (never seen in training):

    BM25 | pretrained E5 | fine-tuned E5 | hybrid (BM25 + fine-tuned E5, RRF)

Each test site is searched as its own repository, as it would be inside one organisation.

    python training/evaluate_retrieval.py --data data/datasets --model models/retriever
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from common import ROOT, read_jsonl, save_json, log
from metrics import retrieval_metrics
from pipeline.index import RepoIndex
from pipeline.models import Retriever


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data" / "datasets"))
    ap.add_argument("--split", default="test")
    ap.add_argument("--model", default=str(ROOT / "models" / "retriever"))
    ap.add_argument("--pretrained", default="", help="base E5 name; default: read from the model's linkguard.json")
    ap.add_argument("--out", default=str(ROOT / "results" / "retrieval.json"))
    ap.add_argument("--device", default="cpu")
    a = ap.parse_args()

    data = Path(a.data)
    corpus = read_jsonl(data / "corpus.jsonl")
    queries = read_jsonl(data / f"retrieval_{a.split}.jsonl")
    meta = json.loads((Path(a.model) / "linkguard.json").read_text()) if (Path(a.model) / "linkguard.json").exists() else {}
    base = a.pretrained or meta.get("base", "intfloat/e5-small-v2")
    log(f"{len(queries)} {a.split} queries; pretrained = {base}; fine-tuned = {a.model}")
    tuned = Retriever(a.model, device=a.device) if Path(a.model).exists() else None
    pre = Retriever(base, device=a.device)

    pages_by_site = defaultdict(list)
    for c in corpus:
        pages_by_site[c["site"]].append((c["id"], c["title"], c["text"]))
    systems = {"BM25": [], "E5 pretrained": [], "E5 fine-tuned": [], "Hybrid BM25 + E5 fine-tuned (RRF)": []}
    gold = []
    for site in sorted({q["site"] for q in queries}):
        qs = [q for q in queries if q["site"] == site]
        idx_pre = RepoIndex(pages_by_site[site], retriever=pre)
        idx_tuned = RepoIndex(pages_by_site[site], retriever=tuned) if tuned else None
        for q in qs:
            gold.append(q["pos_id"])
            systems["BM25"].append([h["url"] for h in idx_pre.search(q["query"], 10, mode="bm25")])
            systems["E5 pretrained"].append([h["url"] for h in idx_pre.search(q["query"], 10, mode="e5")])
            if idx_tuned:
                systems["E5 fine-tuned"].append([h["url"] for h in idx_tuned.search(q["query"], 10, mode="e5")])
                systems["Hybrid BM25 + E5 fine-tuned (RRF)"].append(
                    [h["url"] for h in idx_tuned.search(q["query"], 10, mode="hybrid")])
        log(f"  {site}: {len(qs)} queries over {len(pages_by_site[site])} pages")
    results = {name: retrieval_metrics(r, gold) for name, r in systems.items() if r}
    save_json(a.out, {"split": a.split, "sites": sorted({q['site'] for q in queries}), "results": results})
    cols = ["recall@1", "recall@5", "recall@10", "mrr@10", "ndcg@10"]
    print("\n| System | " + " | ".join(cols) + " |\n|---|" + "---|" * len(cols))
    for name, m in results.items():
        print(f"| {name} | " + " | ".join(f"{m[c]:.3f}" for c in cols) + " |")
    print(f"\n{len(gold)} queries; saved to {a.out}")


if __name__ == "__main__":
    main()
