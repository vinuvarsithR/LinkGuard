"""How text is shaped before it goes into a model.

Training (training/*.py) and the running app (pipeline/models.py) both import
these functions, so a model always sees text in exactly the shape it was trained on.
"""
from __future__ import annotations

import re

PAGE_CHARS = 1500      # ~300-400 tokens: enough for title + opening paragraphs
QUERY_CHARS = 600


def squash(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def page_text(title: str, text: str, max_chars: int = PAGE_CHARS) -> str:
    """A page as one string: title first, then the start of the body text."""
    title, text = squash(title), squash(text)
    if title and text.startswith(title):
        text = text[len(title):].lstrip(" -|:")
    return (f"{title}. {text}" if title else text)[:max_chars]


def query_text(anchor: str, context: str, doc_title: str = "", max_chars: int = QUERY_CHARS) -> str:
    """A broken link as a search query: what the author called it + the sentence around it."""
    parts = []
    anchor, context, doc_title = squash(anchor), squash(context), squash(doc_title)
    if anchor and not re.match(r"^(https?://|www\.)", anchor, re.I):
        parts.append(anchor)
    if context:
        parts.append(context)
    if doc_title:
        parts.append(f"(from: {doc_title})")
    return " | ".join(parts)[:max_chars]


# E5 models expect these prefixes (Wang et al., 2022, "Text Embeddings by Weakly-Supervised Contrastive Pre-training")
def e5_query(s: str) -> str:
    return "query: " + s


def e5_passage(s: str) -> str:
    return "passage: " + s
