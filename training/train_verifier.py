"""Model 2: a cross-encoder that answers "is page B the same content as the original page A?".

It replaces the hand-set score (40 text + 20 title + 15 site + 15 source + 10 fresh).
Positives: the same address at two points in time (Wayback copy vs now) and lightly edited copies.
Negatives: the most similar OTHER page on the same site, the homepage, error pages, random pages.

After training it is calibrated on the validation sites (temperature scaling) and two
thresholds are chosen there and saved to linkguard.json:
    auto_threshold    lowest probability with >= 98% precision on validation  -> auto-fix
    suggest_threshold best-F1 probability on validation                       -> suggest to a person

Run on Google Colab (GPU):
    python training/train_verifier.py --data data/datasets --out models/verifier
"""
from __future__ import annotations

import argparse
import random
from pathlib import Path

from common import (ROOT, read_jsonl, set_seed, device, batches, optimizer_and_schedule, save_json, log,
                    fit_temperature, threshold_for_precision, best_f1_threshold)
from metrics import binary_metrics, roc_auc, ece
from pipeline.textfmt import page_text


def logits_for(model, tok, rows, dev, max_len, bs=32):
    import torch
    model.eval()
    out = []
    for b in batches(rows, bs, False):
        enc = tok([page_text(r["a_title"], r["a_text"]) for r in b], [page_text(r["b_title"], r["b_text"]) for r in b],
                  padding=True, truncation="longest_first", max_length=max_len, return_tensors="pt").to(dev)
        with torch.no_grad(), torch.autocast(device_type=dev.type, dtype=torch.float16, enabled=dev.type == "cuda"):
            out += model(**enc).logits.float().view(-1).tolist()
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(ROOT / "data" / "datasets"))
    ap.add_argument("--out", default=str(ROOT / "models" / "verifier"))
    ap.add_argument("--base", default="cross-encoder/ms-marco-MiniLM-L-6-v2")
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--lr", type=float, default=2e-5)
    ap.add_argument("--max-len", type=int, default=512)
    ap.add_argument("--auto-precision", type=float, default=0.98)
    ap.add_argument("--seed", type=int, default=13)
    a = ap.parse_args()

    import math
    import torch
    from transformers import AutoTokenizer, AutoModelForSequenceClassification
    set_seed(a.seed)
    dev = device()
    data = Path(a.data)
    train, val = read_jsonl(data / "verifier_train.jsonl"), read_jsonl(data / "verifier_val.jsonl")
    log(f"device={dev} base={a.base} train={len(train)} val={len(val)}")
    tok = AutoTokenizer.from_pretrained(a.base)
    model = AutoModelForSequenceClassification.from_pretrained(a.base, num_labels=1, ignore_mismatched_sizes=True).to(dev)

    pos = sum(r["label"] for r in train)
    pos_weight = torch.tensor([(len(train) - pos) / max(1, pos)], device=dev)   # balance the classes
    bce = torch.nn.BCEWithLogitsLoss(pos_weight=pos_weight)
    rnd = random.Random(a.seed)
    steps = a.epochs * ((len(train) + a.batch - 1) // a.batch)
    opt, sch = optimizer_and_schedule(model, a.lr, steps)
    scaler = torch.amp.GradScaler(enabled=dev.type == "cuda")
    best, best_state = -1.0, None
    for ep in range(1, a.epochs + 1):
        model.train()
        total = 0.0
        for b in batches(train, a.batch, True, rnd):
            # also show each pair the other way round: "same content" does not depend on order
            if rnd.random() < 0.5:
                b = [dict(r, a_title=r["b_title"], a_text=r["b_text"], b_title=r["a_title"], b_text=r["a_text"]) for r in b]
            enc = tok([page_text(r["a_title"], r["a_text"]) for r in b], [page_text(r["b_title"], r["b_text"]) for r in b],
                      padding=True, truncation="longest_first", max_length=a.max_len, return_tensors="pt").to(dev)
            y = torch.tensor([float(r["label"]) for r in b], device=dev)
            with torch.autocast(device_type=dev.type, dtype=torch.float16, enabled=dev.type == "cuda"):
                z = model(**enc).logits.view(-1)
            loss = bce(z.float(), y)
            opt.zero_grad()
            scaler.scale(loss).backward()
            scaler.unscale_(opt)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            scaler.step(opt); scaler.update(); sch.step()
            total += loss.item()
        z = logits_for(model, tok, val, dev, a.max_len) if val else []
        auc = roc_auc([1 / (1 + math.exp(-v)) for v in z], [r["label"] for r in val]) if val else None
        log(f"epoch {ep}: train loss {total:.3f}  val ROC-AUC {auc}")
        score = auc if auc is not None else -ep
        if score > best:
            best = score
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
    model.load_state_dict(best_state)

    # calibrate + choose thresholds on validation sites
    settings = {"base": a.base, "temperature": 1.0, "auto_threshold": 0.95, "suggest_threshold": 0.6, "args": vars(a)}
    if val:
        z = logits_for(model, tok, val, dev, a.max_len)
        y = [r["label"] for r in val]
        t = fit_temperature(z, y)
        probs = [1 / (1 + math.exp(-v / t)) for v in z]
        auto = threshold_for_precision(probs, y, a.auto_precision)
        settings.update({
            "temperature": round(t, 4),
            "auto_threshold": round(auto, 4) if auto is not None else 0.99,
            "suggest_threshold": round(best_f1_threshold(probs, y), 4),
            "val": {"roc_auc": roc_auc(probs, y), "ece": ece(probs, y)}})
        settings["val"]["at_auto"] = binary_metrics(probs, y, settings["auto_threshold"])
        settings["val"]["at_suggest"] = binary_metrics(probs, y, settings["suggest_threshold"])
        if auto is None:
            settings["note"] = f"no threshold reached {a.auto_precision:.0%} precision on validation; auto-fix set to 0.99"
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(out)
    tok.save_pretrained(out)
    save_json(out / "linkguard.json", settings)
    log(f"saved to {out}: {settings.get('val')}")


if __name__ == "__main__":
    main()
