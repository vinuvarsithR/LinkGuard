"""Model 1: fine-tune E5 to find the page a broken link pointed to, inside the organisation's own pages.

Query  = the link's anchor text + the sentence around it (+ the document's title)
Target = the page the link pointed to (title + opening text)
Loss   = contrastive (InfoNCE) with in-batch negatives + BM25 hard negatives from the same site.

Run on Google Colab (GPU):
    python training/train_retriever.py --data data/datasets --out models/retriever
Then copy models/retriever to the laptop; the app loads it on CPU.
"""
from __future__ import annotations

import argparse
import random
from collections import defaultdict
from pathlib import Path

from common import ROOT, read_jsonl, set_seed, device, batches, optimizer_and_schedule, save_json, log  # noqa
from metrics import retrieval_metrics
from pipeline.textfmt import page_text, e5_query, e5_passage


def mean_pool(out, mask):
    import torch
    m = mask.unsqueeze(-1).to(out.last_hidden_state.dtype)
    return (out.last_hidden_state * m).sum(1) / m.sum(1).clamp(min=1e-6)


class Encoder:
    def __init__(self, name: str, dev):
        from transformers import AutoTokenizer, AutoModel
        self.tok = AutoTokenizer.from_pretrained(name)
        self.model = AutoModel.from_pretrained(name).to(dev)
        self.dev = dev

    def embed(self, texts: list[str], max_len: int, grad: bool = False):
        import torch
        enc = self.tok(texts, padding=True, truncation=True, max_length=max_len, return_tensors="pt").to(self.dev)
        ctx = torch.enable_grad() if grad else torch.no_grad()
        with ctx, torch.autocast(device_type=self.dev.type, dtype=torch.float16, enabled=self.dev.type == "cuda"):
            e = mean_pool(self.model(**enc), enc["attention_mask"])
        return torch.nn.functional.normalize(e.float(), dim=-1)


def evaluate(enc: Encoder, queries: list[dict], corpus: dict, args) -> dict:
    """Rank every page of the query's own site (each site = one organisation's repository)."""
    import torch
    enc.model.eval()
    by_site = defaultdict(list)
    for pid, c in corpus.items():
        by_site[c["site"]].append(pid)
    ranked, gold = [], []
    for site in sorted({q["site"] for q in queries}):
        ids = by_site[site]
        P = torch.cat([enc.embed([e5_passage(page_text(corpus[i]["title"], corpus[i]["text"])) for i in b], args.p_len)
                       for b in batches(ids, 64, False)])
        qs = [q for q in queries if q["site"] == site]
        for b in batches(qs, 64, False):
            Q = enc.embed([e5_query(q["query"]) for q in b], args.q_len)
            top = (Q @ P.T).topk(min(10, len(ids)), dim=1).indices.tolist()
            for q, t in zip(b, top):
                ranked.append([ids[j] for j in t])
                gold.append(q["pos_id"])
    return retrieval_metrics(ranked, gold)


def save_st(enc: Encoder, out: Path, meta: dict, args):
    """Save as a sentence-transformers folder (mean pooling + normalise), loadable on CPU."""
    out.mkdir(parents=True, exist_ok=True)
    enc.model.save_pretrained(out)
    enc.tok.save_pretrained(out)
    dim = enc.model.config.hidden_size
    save_json(out / "modules.json", [
        {"idx": 0, "name": "0", "path": "", "type": "sentence_transformers.models.Transformer"},
        {"idx": 1, "name": "1", "path": "1_Pooling", "type": "sentence_transformers.models.Pooling"},
        {"idx": 2, "name": "2", "path": "2_Normalize", "type": "sentence_transformers.models.Normalize"}])
    save_json(out / "sentence_bert_config.json", {"max_seq_length": args.p_len, "do_lower_case": False})
    save_json(out / "1_Pooling" / "config.json", {
        "word_embedding_dimension": dim, "pooling_mode_cls_token": False, "pooling_mode_mean_tokens": True,
        "pooling_mode_max_tokens": False, "pooling_mode_mean_sqrt_len_tokens": False})
    (out / "2_Normalize").mkdir(exist_ok=True)
    save_json(out / "linkguard.json", meta)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(ROOT / "data" / "datasets"))
    ap.add_argument("--out", default=str(ROOT / "models" / "retriever"))
    ap.add_argument("--base", default="intfloat/e5-small-v2", help="or intfloat/e5-base-v2 (better, ~3x slower on CPU)")
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=2e-5)
    ap.add_argument("--tau", type=float, default=0.02, help="contrastive temperature")
    ap.add_argument("--hard", type=int, default=1, help="hard negatives per query in each batch")
    ap.add_argument("--q-len", type=int, default=96)
    ap.add_argument("--p-len", type=int, default=256)
    ap.add_argument("--seed", type=int, default=13)
    a = ap.parse_args()

    import torch
    set_seed(a.seed)
    dev = device()
    data = Path(a.data)
    corpus = {c["id"]: c for c in read_jsonl(data / "corpus.jsonl")}
    train, val = read_jsonl(data / "retrieval_train.jsonl"), read_jsonl(data / "retrieval_val.jsonl")
    log(f"device={dev} base={a.base} train={len(train)} val={len(val)} corpus={len(corpus)}")

    enc = Encoder(a.base, dev)
    base_metrics = evaluate(enc, val, corpus, a) if val else {}
    log(f"pretrained E5 on val: {base_metrics}")

    rnd = random.Random(a.seed)
    steps = a.epochs * ((len(train) + a.batch - 1) // a.batch)
    opt, sch = optimizer_and_schedule(enc.model, a.lr, steps)
    scaler = torch.amp.GradScaler(enabled=dev.type == "cuda")
    best, best_metrics = -1.0, {}
    for ep in range(1, a.epochs + 1):
        enc.model.train()
        total = 0.0
        for b in batches(train, a.batch, True, rnd):
            # avoid two queries with the same target in one batch (they would count as false negatives)
            seen, bb = set(), []
            for q in b:
                if q["pos_id"] not in seen:
                    seen.add(q["pos_id"]); bb.append(q)
            pids = [q["pos_id"] for q in bb]
            for q in bb:
                pids += [n for n in q.get("neg_ids", [])[: a.hard] if n not in seen and n in corpus]
            Q = enc.embed([e5_query(q["query"]) for q in bb], a.q_len, grad=True)
            P = enc.embed([e5_passage(page_text(corpus[p]["title"], corpus[p]["text"])) for p in pids], a.p_len, grad=True)
            logits = Q @ P.T / a.tau
            loss = torch.nn.functional.cross_entropy(logits, torch.arange(len(bb), device=dev))
            opt.zero_grad()
            scaler.scale(loss).backward()
            scaler.unscale_(opt)
            torch.nn.utils.clip_grad_norm_(enc.model.parameters(), 1.0)
            scaler.step(opt); scaler.update(); sch.step()
            total += loss.item()
        m = evaluate(enc, val, corpus, a) if val else {"mrr@10": -ep}
        log(f"epoch {ep}: train loss {total:.3f}  val {m}")
        if m["mrr@10"] > best:
            best, best_metrics = m["mrr@10"], m
            save_st(enc, Path(a.out), {"base": a.base, "epoch": ep, "val": m, "val_pretrained": base_metrics,
                                       "args": vars(a)}, a)
    log(f"saved best model (val MRR@10 {best}) to {a.out}")


if __name__ == "__main__":
    main()
