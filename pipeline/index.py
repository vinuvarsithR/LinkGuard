"""Search index over the organisation's own pages: BM25 + E5, fused with Reciprocal Rank Fusion.

The pages come from the local snapshot store (filled by scans and by
`python -m pipeline.seed_snapshots`). Nothing here talks to the internet.

    BM25   - Robertson & Zaragoza (2009), via the rank-bm25 package
    E5     - Wang et al. (2022); our fine-tuned copy lives in models/retriever
    RRF    - Cormack, Clarke & Buettcher (SIGIR 2009), k = 60
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import numpy as np

from .textfmt import page_text

TOKEN = re.compile(r"[a-z0-9]+")
STOP = set("a an and are as at be by for from has in is it its of on or that the this to was were will with".split())


def tokenize(s: str) -> list[str]:
    return [t for t in TOKEN.findall((s or "").lower()) if t not in STOP]


def rrf(rankings: list[list[int]], k: int = 60) -> list[tuple[int, float]]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, doc in enumerate(ranking):
            scores[doc] = scores.get(doc, 0.0) + 1.0 / (k + rank + 1)
    return sorted(scores.items(), key=lambda x: -x[1])


class RepoIndex:
    def __init__(self, pages: list[tuple[str, str, str]], retriever=None, cache_dir: Path | None = None):
        """pages: [(url, title, text)]"""
        from rank_bm25 import BM25Okapi
        self.urls = [p[0] for p in pages]
        self.titles = [p[1] or "" for p in pages]
        self.texts = [page_text(p[1], p[2]) for p in pages]
        self.full = {p[0]: (p[1] or "", p[2] or "") for p in pages}
        self.bm25 = BM25Okapi([tokenize(t) for t in self.texts]) if pages else None
        self.retriever = retriever
        self.emb = None
        if retriever is not None and pages:
            self.emb = self._embeddings(cache_dir)

    def _embeddings(self, cache_dir):
        key = hashlib.sha256(("\n".join(self.texts) + str(self.retriever.folder)).encode("utf-8", "ignore")).hexdigest()[:16]
        f = Path(cache_dir) / f"emb_{key}.npy" if cache_dir else None
        if f and f.exists():
            return np.load(f)
        emb = self.retriever.encode_passages(self.texts)
        if f:
            f.parent.mkdir(parents=True, exist_ok=True)
            np.save(f, emb)
        return emb

    def __len__(self):
        return len(self.urls)

    def search(self, query: str, k: int = 10, mode: str = "hybrid", depth: int = 100,
               exclude: set[str] | None = None, extra_query_vec=None) -> list[dict]:
        """mode: bm25 | e5 | hybrid. Returns [{url, title, score, ranks}] best first."""
        if not self.urls:
            return []
        exclude = exclude or set()
        lists, ranks_by = [], {}
        if mode in ("bm25", "hybrid") and self.bm25 is not None:
            s = self.bm25.get_scores(tokenize(query))
            # rank-bm25 can give negative scores to very common words, so rank by score without a cut-off
            order = [int(i) for i in np.argsort(-s)[:depth]] if np.ptp(s) > 0 else []
            lists.append(order); ranks_by["bm25"] = order
        if mode in ("e5", "hybrid") and self.emb is not None:
            qv = self.retriever.encode_queries([query])[0]
            order = [int(i) for i in np.argsort(-(self.emb @ qv))[:depth]]
            lists.append(order); ranks_by["e5"] = order
            if extra_query_vec is not None:   # e.g. the saved original page itself
                order2 = [int(i) for i in np.argsort(-(self.emb @ extra_query_vec))[:depth]]
                lists.append(order2); ranks_by["e5_original"] = order2
        fused = rrf(lists) if len(lists) > 1 else [(d, 1.0 / (61 + r)) for r, d in enumerate(lists[0])] if lists else []
        out = []
        for doc, score in fused:
            if self.urls[doc] in exclude:
                continue
            out.append({"url": self.urls[doc], "title": self.titles[doc], "score": round(score, 5),
                        "ranks": {n: (o.index(doc) + 1 if doc in o else None) for n, o in ranks_by.items()}})
            if len(out) >= k:
                break
        return out
