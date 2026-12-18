"""Shared helpers for the three training scripts (plain PyTorch + Hugging Face transformers)."""
from __future__ import annotations

import json
import math
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def read_jsonl(p) -> list[dict]:
    p = Path(p)
    if not p.exists():
        return []
    with open(p, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def set_seed(seed: int):
    import numpy as np
    import torch
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def device():
    import torch
    return torch.device("cuda" if torch.cuda.is_available() else "cpu")


def batches(items: list, size: int, shuffle: bool, rnd: random.Random | None = None):
    idx = list(range(len(items)))
    if shuffle:
        (rnd or random).shuffle(idx)
    for i in range(0, len(idx), size):
        yield [items[j] for j in idx[i:i + size]]


def optimizer_and_schedule(model, lr: float, total_steps: int, warmup_frac: float = 0.1, weight_decay: float = 0.01):
    import torch
    from transformers import get_linear_schedule_with_warmup
    no_decay = ("bias", "LayerNorm.weight", "layer_norm.weight")
    groups = [
        {"params": [p for n, p in model.named_parameters() if not any(k in n for k in no_decay)], "weight_decay": weight_decay},
        {"params": [p for n, p in model.named_parameters() if any(k in n for k in no_decay)], "weight_decay": 0.0},
    ]
    opt = torch.optim.AdamW(groups, lr=lr)
    sch = get_linear_schedule_with_warmup(opt, int(warmup_frac * total_steps), max(1, total_steps))
    return opt, sch


def save_json(p, obj):
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(obj, indent=1), encoding="utf-8")


def log(msg: str):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# ---------------------------------------------------------------- calibration + thresholds

def fit_temperature(logits: list[float], labels: list[int]) -> float:
    """Temperature scaling (Guo et al., ICML 2017) for a binary classifier: one number, fitted on validation data."""
    import torch
    z = torch.tensor(logits, dtype=torch.float32)
    y = torch.tensor(labels, dtype=torch.float32)
    log_t = torch.zeros(1, requires_grad=True)
    opt = torch.optim.LBFGS([log_t], lr=0.1, max_iter=200)
    bce = torch.nn.BCEWithLogitsLoss()

    def closure():
        opt.zero_grad()
        loss = bce(z / log_t.exp(), y)
        loss.backward()
        return loss
    opt.step(closure)
    t = float(log_t.exp())
    return t if math.isfinite(t) and 0.05 < t < 20 else 1.0


def threshold_for_precision(probs: list[float], labels: list[int], target: float, min_support: int = 5) -> float | None:
    """Lowest threshold whose precision on validation data is >= target (None if never reached)."""
    pairs = sorted(zip(probs, labels), key=lambda x: -x[0])
    tp = fp = 0
    best = None
    for p, y in pairs:
        tp += y
        fp += 1 - y
        if tp + fp >= min_support and tp / (tp + fp) >= target:
            best = p
    return best


def best_f1_threshold(probs: list[float], labels: list[int]) -> float:
    best, best_t = -1.0, 0.5
    for t in sorted(set(round(p, 3) for p in probs)):
        tp = sum(1 for p, y in zip(probs, labels) if p >= t and y == 1)
        fp = sum(1 for p, y in zip(probs, labels) if p >= t and y == 0)
        fn = sum(1 for p, y in zip(probs, labels) if p < t and y == 1)
        f1 = 2 * tp / max(1, 2 * tp + fp + fn)
        if f1 > best:
            best, best_t = f1, t
    return best_t
