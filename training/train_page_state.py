"""Model 3: a small text classifier for what a page that "opens fine" really is:
ok / not_found (soft-404 or error page) / parked (domain for sale) / login (sign-in or access wall).

Training labels come from LinkGuard's own rules (weak supervision). The model's job is
to generalise beyond the exact phrases in those rules (other wordings, languages, layouts).
It must therefore be judged on a HUMAN-labelled test set (training/label_sheet.py),
never on the rule labels alone.

Run on Google Colab (GPU):
    python training/train_page_state.py --data data/datasets --out models/page_state
"""
from __future__ import annotations

import argparse
import random
from collections import Counter
from pathlib import Path

from common import ROOT, read_jsonl, set_seed, device, batches, optimizer_and_schedule, save_json, log
from metrics import per_class
from pipeline.textfmt import page_text

LABELS = ["ok", "not_found", "parked", "login"]


def predict(model, tok, rows, dev, max_len, bs=64):
    import torch
    model.eval()
    probs = []
    for b in batches(rows, bs, False):
        enc = tok([page_text(r["title"], r["text"]) for r in b], padding=True, truncation=True,
                  max_length=max_len, return_tensors="pt").to(dev)
        with torch.no_grad():
            probs += torch.softmax(model(**enc).logits.float(), -1).tolist()
    return probs


def decide(p: list[float], threshold: float) -> str:
    """Call a page not-ok only when the model is sure; otherwise 'ok' (the rules still run)."""
    i = max(range(len(p)), key=p.__getitem__)
    return LABELS[i] if (LABELS[i] == "ok" or p[i] >= threshold) else "ok"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(ROOT / "data" / "datasets"))
    ap.add_argument("--out", default=str(ROOT / "models" / "page_state"))
    ap.add_argument("--base", default="microsoft/MiniLM-L12-H384-uncased")
    ap.add_argument("--epochs", type=int, default=4)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=4e-5)
    ap.add_argument("--max-len", type=int, default=256)
    ap.add_argument("--seed", type=int, default=13)
    a = ap.parse_args()

    import torch
    from transformers import AutoTokenizer, AutoModelForSequenceClassification
    set_seed(a.seed)
    dev = device()
    data = Path(a.data)
    train = [r for r in read_jsonl(data / "page_state_train.jsonl") if r["label"] in LABELS]
    val = [r for r in read_jsonl(data / "page_state_val.jsonl") if r["label"] in LABELS]
    counts = Counter(r["label"] for r in train)
    log(f"device={dev} base={a.base} train={dict(counts)} val={dict(Counter(r['label'] for r in val))}")
    tok = AutoTokenizer.from_pretrained(a.base)
    model = AutoModelForSequenceClassification.from_pretrained(
        a.base, num_labels=len(LABELS), id2label=dict(enumerate(LABELS)), label2id={l: i for i, l in enumerate(LABELS)},
        ignore_mismatched_sizes=True).to(dev)

    # rare classes count more (inverse frequency, capped)
    w = torch.tensor([min(20.0, len(train) / (len(LABELS) * max(1, counts[l]))) for l in LABELS], device=dev)
    ce = torch.nn.CrossEntropyLoss(weight=w)
    rnd = random.Random(a.seed)
    steps = a.epochs * ((len(train) + a.batch - 1) // a.batch)
    opt, sch = optimizer_and_schedule(model, a.lr, steps)
    best, best_state = -1.0, None
    for ep in range(1, a.epochs + 1):
        model.train()
        total = 0.0
        for b in batches(train, a.batch, True, rnd):
            enc = tok([page_text(r["title"], r["text"]) for r in b], padding=True, truncation=True,
                      max_length=a.max_len, return_tensors="pt").to(dev)
            y = torch.tensor([LABELS.index(r["label"]) for r in b], device=dev)
            loss = ce(model(**enc).logits.float(), y)
            opt.zero_grad(); loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step(); sch.step()
            total += loss.item()
        if val:
            pr = predict(model, tok, val, dev, a.max_len)
            m = per_class([decide(p, 0.5) for p in pr], [r["label"] for r in val], LABELS)
            score = m["macro_f1"]
        else:
            m, score = {}, -ep
        log(f"epoch {ep}: train loss {total:.3f}  val macro-F1 {m.get('macro_f1')}")
        if score > best:
            best, best_state = score, {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
    model.load_state_dict(best_state)

    # threshold: the lowest confidence at which "not ok" calls are still >= 95% precise on validation
    threshold, val_report = 0.9, {}
    if val:
        pr = predict(model, tok, val, dev, a.max_len)
        gold = [r["label"] for r in val]
        for t in [0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.98]:
            pred = [decide(p, t) for p in pr]
            flagged = [(p, g) for p, g in zip(pred, gold) if p != "ok"]
            prec = sum(p == g for p, g in flagged) / len(flagged) if flagged else 0.0
            if flagged and prec >= 0.95:
                threshold = t
                break
        val_report = per_class([decide(p, threshold) for p in pr], gold, LABELS)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(out)
    tok.save_pretrained(out)
    save_json(out / "linkguard.json", {"base": a.base, "threshold": threshold, "labels": LABELS,
                                       "val_weak_labels": val_report, "args": vars(a),
                                       "note": "validation uses rule (weak) labels; report test results on human labels"})
    log(f"saved to {out}; threshold {threshold}; val {val_report.get('macro_f1')}")


if __name__ == "__main__":
    main()
