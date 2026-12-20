"""Loads LinkGuard's three trained models for CPU inference. Every model is optional.

    models/retriever/    fine-tuned E5 (sentence-transformers folder)  -> finds where a page moved
    models/verifier/     cross-encoder (sentence-transformers folder)  -> "same content?" probability
    models/page_state/   text classifier (transformers folder)         -> ok / not_found / parked / login

If a folder is missing, or torch / sentence-transformers are not installed, that
model is simply off and LinkGuard falls back to its rules, so the app always runs.
Each folder may hold a linkguard.json with thresholds chosen on the validation set.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from .textfmt import page_text, e5_query, e5_passage


def _settings(folder: Path, defaults: dict) -> dict:
    out = dict(defaults)
    f = folder / "linkguard.json"
    if f.exists():
        try:
            out.update(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            pass
    return out


class Retriever:
    def __init__(self, folder, device: str = "cpu"):
        """folder: a trained model folder, or a Hugging Face name such as intfloat/e5-small-v2 (for baselines)."""
        from sentence_transformers import SentenceTransformer
        self.folder = Path(folder)
        self.model = SentenceTransformer(str(folder), device=device)
        self.settings = _settings(self.folder, {"name": self.folder.name})

    def encode_queries(self, texts: list[str]):
        return self.model.encode([e5_query(t) for t in texts], batch_size=32,
                                 normalize_embeddings=True, convert_to_numpy=True)

    def encode_passages(self, texts: list[str]):
        return self.model.encode([e5_passage(t) for t in texts], batch_size=32,
                                 normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)


class Verifier:
    def __init__(self, folder: Path):
        from sentence_transformers import CrossEncoder
        self.folder = folder
        self.model = CrossEncoder(str(folder), device="cpu", max_length=512)
        s = _settings(folder, {"auto_threshold": 0.95, "suggest_threshold": 0.60, "temperature": 1.0})
        self.auto_threshold = float(s["auto_threshold"])
        self.suggest_threshold = float(s["suggest_threshold"])
        self.temperature = float(s["temperature"])

    def prob_same(self, original: tuple[str, str], candidates: list[tuple[str, str]]) -> list[float]:
        """original / candidates are (title, text). Returns P(same content) for each candidate."""
        if not candidates:
            return []
        a = page_text(*original)
        pairs = [(a, page_text(*c)) for c in candidates]
        # a 1-label CrossEncoder returns sigmoid(logit); undo it so temperature scaling can be applied
        probs = self.model.predict(pairs, convert_to_numpy=True, show_progress_bar=False)
        out = []
        for p in list(probs.reshape(-1)):
            p = min(max(float(p), 1e-6), 1 - 1e-6)
            z = math.log(p / (1 - p)) / self.temperature   # temperature scaling (calibration)
            out.append(1.0 / (1.0 + math.exp(-z)))
        return out


class PageState:
    def __init__(self, folder: Path):
        import torch
        from transformers import AutoTokenizer, AutoModelForSequenceClassification
        self.torch = torch
        self.folder = folder
        self.tok = AutoTokenizer.from_pretrained(str(folder))
        self.model = AutoModelForSequenceClassification.from_pretrained(str(folder)).eval()
        self.labels = [self.model.config.id2label[i] for i in range(self.model.config.num_labels)]
        s = _settings(folder, {"threshold": 0.90})
        self.threshold = float(s["threshold"])

    def predict(self, title: str, text: str) -> dict:
        enc = self.tok(page_text(title, text), truncation=True, max_length=256, return_tensors="pt")
        with self.torch.no_grad():
            p = self.torch.softmax(self.model(**enc).logits[0], dim=-1).tolist()
        i = max(range(len(p)), key=p.__getitem__)
        return {"label": self.labels[i], "prob": round(p[i], 4),
                "probs": {l: round(v, 4) for l, v in zip(self.labels, p)}}


class Models:
    """Holds whichever models could be loaded. `status` explains what is on and why."""

    # The page-state model is off unless asked for: on the 20 Dec 2026 test sites it scored macro-F1 0.23
    # against 0.86 for the rules (judged on rule labels; no human labels yet). Turn it on with
    # "use_page_state": true in settings.json once a retrained model beats the rules on human labels.
    DEFAULT_USE = ("retriever", "verifier")

    def __init__(self, models_dir: Path | str | None, use=DEFAULT_USE):
        self.retriever = self.verifier = self.page_state = None
        self.status: dict[str, str] = {}
        root = Path(models_dir) if models_dir else None
        for name, cls in (("retriever", Retriever), ("verifier", Verifier), ("page_state", PageState)):
            if name not in use:
                self.status[name] = ("off (weaker than the rules on test; set use_page_state in settings.json)"
                                     if name == "page_state" else "off (not selected)")
                continue
            folder = root / name if root else None
            if folder is None or not folder.exists():
                self.status[name] = "off (no trained model folder)"
                continue
            try:
                setattr(self, name, cls(folder))
                self.status[name] = f"on ({folder})"
            except ImportError as e:
                self.status[name] = f"off (library missing: {e.name}; pip install -r requirements-ml.txt)"
            except Exception as e:
                self.status[name] = f"off (could not load: {type(e).__name__}: {e})"

    @property
    def any(self) -> bool:
        return any((self.retriever, self.verifier, self.page_state))
