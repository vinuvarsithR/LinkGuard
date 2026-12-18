"""Step 2 (laptop, no internet needed): turn data/raw into the three training datasets.

    python training/make_datasets.py --raw data/raw --out data/datasets

Splits are made PER SITE (train / val / test), so no page, link or wording from a
test site is ever seen in training. This prevents the leakage that makes random
link-level splits look far better than they are.

Writes data/datasets/:
    corpus.jsonl                     every usable page: {id, site, url, title, text}
    retrieval_{train,val,test}.jsonl {qid, site, query, pos_id, neg_ids}        -> model 1 (E5)
    verifier_{train,val,test}.jsonl  {site, a_title, a_text, b_title, b_text, label, kind}   -> model 2
    page_state_{train,val,test}.jsonl {site, title, text, label, source}       -> model 3
    splits.json, stats.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.check import NOT_FOUND_WORDS, PARKED_WORDS, CAPTCHA_WORDS  # noqa: E402
from pipeline.index import RepoIndex  # noqa: E402
from pipeline.sitecrawl import canon  # noqa: E402
from pipeline.textfmt import query_text  # noqa: E402

MIN_TEXT = 200
PAGE_STATE_LABELS = ["ok", "not_found", "parked", "login"]


def read_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    with open(p, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def write_jsonl(p: Path, rows):
    with open(p, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def assign_splits(sites: list[str], val_frac: float, test_frac: float, seed: int, fixed: dict) -> dict:
    sites = sorted(sites)
    rnd = random.Random(seed)
    order = sites[:]
    rnd.shuffle(order)
    n = len(order)
    n_test = max(1, round(n * test_frac)) if n >= 3 else 0
    n_val = max(1, round(n * val_frac)) if n >= 3 else 0
    out = {}
    for i, s in enumerate(order):
        out[s] = "test" if i < n_test else "val" if i < n_test + n_val else "train"
    out.update(fixed)
    return out


# ---------------------------------------------------------------- weak labels for page state

def rule_page_state(row: dict, from_probe: bool = False) -> str | None:
    title, text, status = row.get("title") or "", row.get("text") or "", row.get("status", 0)
    head = title + " " + text[:3000]
    if status in (404, 410):
        return "not_found" if len(text) >= 20 else None
    if status != 200:
        return None
    if PARKED_WORDS.search(head):
        return "parked"
    if row.get("has_password") or CAPTCHA_WORDS.search(head[:1500]):
        return "login"
    if NOT_FOUND_WORDS.search(title) or (len(text) < 2000 and NOT_FOUND_WORDS.search(text[:600])):
        return "not_found"
    if from_probe:
        return None          # a made-up address that shows a normal page: not a clean example of anything
    return "ok" if len(text) >= MIN_TEXT else None


# ---------------------------------------------------------------- per-site processing

def drop_sentences(text: str, rnd: random.Random, frac: float = 0.3) -> str:
    sents = re.split(r"(?<=[.!?])\s+", text)
    if len(sents) < 4:
        return text
    keep = [s for s in sents if rnd.random() > frac]
    return " ".join(keep or sents)


def process_site(site_dir: Path, rnd: random.Random, args) -> dict:
    site = site_dir.name
    pages = read_jsonl(site_dir / "pages.jsonl")
    links = read_jsonl(site_dir / "links.jsonl")
    probes = read_jsonl(site_dir / "probes.jsonl")
    external = read_jsonl(site_dir / "external.jsonl")
    archive = read_jsonl(site_dir / "archive.jsonl")

    # usable pages, de-duplicated by final address and by identical text
    corpus, by_url, by_text = [], {}, {}
    for p in pages:
        if p["status"] != 200 or len(p.get("text", "")) < MIN_TEXT:
            continue
        if rule_page_state(p) != "ok":
            continue
        fu = canon(p["final_url"])
        h = hashlib.md5(p["text"][:3000].encode("utf-8", "ignore")).hexdigest()
        if fu in by_url or h in by_text:          # same page reached twice, or a copy of one we have
            pid = by_url.get(fu) or by_text[h]
            by_url.setdefault(fu, pid)
            by_url.setdefault(canon(p["url"]), pid)
            continue
        pid = f"{site}::{len(corpus)}"
        by_text[h] = pid
        corpus.append({"id": pid, "site": site, "url": fu, "title": p["title"], "text": p["text"]})
        by_url[fu] = pid
        by_url.setdefault(canon(p["url"]), pid)
    by_id = {c["id"]: c for c in corpus}
    index = RepoIndex([(c["id"], c["title"], c["text"]) for c in corpus]) if corpus else None

    # ---- retrieval queries (model 1)
    n_src = max(1, len({l["source"] for l in links}))
    target_freq = Counter()
    for l in {(l["source"], canon(l["target"])) for l in links}:
        target_freq[l[1]] += 1
    nav_cut = max(5, args.nav_frac * n_src)
    queries, per_target, seen_q = [], Counter(), set()
    for l in links:
        t = canon(l["target"])
        pid = by_url.get(t)
        if not pid or target_freq[t] > nav_cut:          # menu / footer links are not real citations
            continue
        if by_url.get(canon(l["source"])) == pid:
            continue
        if len((l.get("context") or "").split()) < 6:
            continue
        q = query_text(l.get("anchor", ""), l.get("context", ""), l.get("source_title", ""))
        if (q, pid) in seen_q or per_target[pid] >= args.max_queries_per_target:
            continue
        seen_q.add((q, pid))
        per_target[pid] += 1
        negs = [h["url"] for h in index.search(q, k=args.hard_negatives + 1, mode="bm25", exclude={pid})] if index else []
        queries.append({"qid": f"{site}::q{len(queries)}", "site": site, "query": q, "pos_id": pid,
                        "neg_ids": negs[: args.hard_negatives]})

    # ---- verifier pairs (model 2)
    pairs = []
    home = next((c for c in corpus if urlsplit(c["url"]).path in ("", "/")), None)
    error_pages = [p for p in probes + external if rule_page_state(p, from_probe=True) == "not_found" and p.get("text")]
    old = {canon(a["url"]): a for a in archive if not NOT_FOUND_WORDS.search(a.get("title", "") + a.get("text", "")[:600])
           and not PARKED_WORDS.search(a.get("text", "")[:3000])}
    anchors = [c for c in corpus if c["url"] in old] + rnd.sample(corpus, min(len(corpus), args.augment_pairs))
    for c in anchors:
        ref = old.get(c["url"])
        a_title, a_text = (ref["title"], ref["text"]) if ref else (c["title"], c["text"])
        if ref:
            pairs.append(dict(a_title=a_title, a_text=a_text, b_title=c["title"], b_text=c["text"], label=1, kind="same_url_later"))
        else:
            b_title = c["title"] + rnd.choice(["", f" | {site}", " - Home"])
            pairs.append(dict(a_title=a_title, a_text=a_text, b_title=b_title,
                              b_text=drop_sentences(c["text"], rnd), label=1, kind="augmented"))
        q = (a_title + " " + a_text[:1000])
        for h in (index.search(q, k=2, mode="bm25", exclude={c["id"]}) if index else [])[:1]:
            o = by_id[h["url"]]
            pairs.append(dict(a_title=a_title, a_text=a_text, b_title=o["title"], b_text=o["text"], label=0, kind="similar_page"))
        if home and home["id"] != c["id"] and rnd.random() < 0.5:
            pairs.append(dict(a_title=a_title, a_text=a_text, b_title=home["title"], b_text=home["text"], label=0, kind="homepage"))
        if error_pages and rnd.random() < 0.3:
            e = rnd.choice(error_pages)
            pairs.append(dict(a_title=a_title, a_text=a_text, b_title=e["title"], b_text=e["text"], label=0, kind="error_page"))
        o = rnd.choice(corpus)
        if o["id"] != c["id"] and rnd.random() < 0.3:
            pairs.append(dict(a_title=a_title, a_text=a_text, b_title=o["title"], b_text=o["text"], label=0, kind="random_page"))
    for p in pairs:
        p["site"] = site

    # ---- page state (model 3), weak labels from the rules; the test set gets human labels later
    states = []
    oks = []
    for src, rows in (("page", pages), ("probe", probes), ("external", external)):
        for r in rows:
            lab = rule_page_state(r, from_probe=(src == "probe"))
            if lab is None:
                continue
            item = {"site": site, "title": r.get("title", ""), "text": r.get("text", ""), "label": lab,
                    "source": src, "url": r.get("url", "")}
            (oks if lab == "ok" else states).append(item)
    rnd.shuffle(oks)
    states += oks[: args.max_ok_per_site]

    return {"site": site, "corpus": corpus, "queries": queries, "pairs": pairs, "states": states}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw", default=str(ROOT / "data" / "raw"))
    ap.add_argument("--out", default=str(ROOT / "data" / "datasets"))
    ap.add_argument("--val-frac", type=float, default=0.15)
    ap.add_argument("--test-frac", type=float, default=0.2)
    ap.add_argument("--test-sites", default="", help="comma-separated site folder names to force into test")
    ap.add_argument("--nav-frac", type=float, default=0.2, help="links on more than this share of pages = menu links")
    ap.add_argument("--max-queries-per-target", type=int, default=5)
    ap.add_argument("--hard-negatives", type=int, default=5)
    ap.add_argument("--augment-pairs", type=int, default=150, help="extra positive pairs per site from edited copies")
    ap.add_argument("--max-ok-per-site", type=int, default=150)
    ap.add_argument("--seed", type=int, default=13)
    a = ap.parse_args()

    raw, out = Path(a.raw), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    site_dirs = sorted(d for d in raw.iterdir() if d.is_dir() and (d / "pages.jsonl").exists())
    if not site_dirs:
        sys.exit(f"No collected sites in {raw}. Run training/collect.py first.")
    fixed = {s.strip(): "test" for s in a.test_sites.split(",") if s.strip()}
    splits = assign_splits([d.name for d in site_dirs], a.val_frac, a.test_frac, a.seed, fixed)

    buckets = defaultdict(lambda: defaultdict(list))
    corpus_all = []
    for d in site_dirs:
        r = process_site(d, random.Random(f"{a.seed}-{d.name}"), a)
        sp = splits[d.name]
        corpus_all += r["corpus"]
        buckets["retrieval"][sp] += r["queries"]
        buckets["verifier"][sp] += r["pairs"]
        buckets["page_state"][sp] += r["states"]
        print(f"{d.name:40s} {sp:5s} pages={len(r['corpus']):4d} queries={len(r['queries']):4d} "
              f"pairs={len(r['pairs']):4d} page_states={len(r['states']):4d}")

    write_jsonl(out / "corpus.jsonl", corpus_all)
    stats = {"splits": splits, "sites": len(site_dirs), "corpus_pages": len(corpus_all)}
    for task, by_split in buckets.items():
        for sp in ("train", "val", "test"):
            rows = by_split.get(sp, [])
            write_jsonl(out / f"{task}_{sp}.jsonl", rows)
            key = f"{task}_{sp}"
            if task == "retrieval":
                stats[key] = len(rows)
            else:
                stats[key] = dict(Counter(str(r["label"]) for r in rows))
    (out / "splits.json").write_text(json.dumps(splits, indent=1), encoding="utf-8")
    (out / "stats.json").write_text(json.dumps(stats, indent=1), encoding="utf-8")
    print(json.dumps(stats, indent=1))


if __name__ == "__main__":
    main()
