"""Pick real links for the end-to-end test, from the pages collected by training/collect.py.

Every link here sits in a real page, with its real anchor text and sentence. Two pools:
  suspect - links whose target already failed once during collection (crawled internal pages with a
            non-200 status, outbound links in external.jsonl that failed or were not 200)
  other   - everything else (most of these will turn out to work)
All suspects are kept (up to --max-suspect), then the sample is filled at random from the rest, with at most
--per-site links from any one site. The output CSV is the labelling sheet for evaluate_end_to_end.py:

    python training/sample_real_links.py --raw data/raw --n 400 --out labels/real_links.csv

The gold / correct_replacement columns are left empty for the labeller. The labeller must NOT run LinkGuard
on these links before labelling (see training/LABELLING.md).
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent

SKIP_HOSTS = ("twitter.com/intent", "x.com/intent", "facebook.com/sharer", "linkedin.com/share", "reddit.com/submit",
              "mailto:", "javascript:")
COLUMNS = ["id", "url", "gold", "correct_replacement", "doc_date", "anchor", "context", "source_page", "site",
           "split", "pool", "label_notes", "label_confidence", "labeller"]


def canon(u: str) -> str:
    p = urlsplit(u)
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path or "/", p.query, ""))


def read_jsonl(p: Path):
    if not p.exists():
        return []
    with open(p, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw", default=str(ROOT / "data" / "raw"))
    ap.add_argument("--stats", default=str(ROOT / "data" / "datasets" / "stats.json"))
    ap.add_argument("--n", type=int, default=400)
    ap.add_argument("--max-suspect", type=int, default=220)
    ap.add_argument("--per-site", type=int, default=60)
    ap.add_argument("--seed", type=int, default=20261220)
    ap.add_argument("--out", default=str(ROOT / "labels" / "real_links.csv"))
    a = ap.parse_args()
    rnd = random.Random(a.seed)
    splits = json.loads(Path(a.stats).read_text())["splits"] if Path(a.stats).exists() else {}

    candidates = {}           # canon(url) -> row (first place it appears)
    suspect = set()
    for site_dir in sorted(p for p in Path(a.raw).iterdir() if p.is_dir()):
        site = site_dir.name
        status = {canon(p["url"]): p["status"] for p in read_jsonl(site_dir / "pages.jsonl")}
        status.update({canon(p["final_url"] or p["url"]): p["status"] for p in read_jsonl(site_dir / "pages.jsonl")})
        for e in read_jsonl(site_dir / "external.jsonl"):
            if e.get("error") or e.get("status") != 200:
                suspect.add(canon(e["url"]))
        for l in read_jsonl(site_dir / "links.jsonl"):
            t = l.get("target", "")
            if not t.startswith(("http://", "https://")) or any(s in t for s in SKIP_HOSTS):
                continue
            c = canon(t)
            if status.get(c, 200) not in (200, 0) and c in status:
                suspect.add(c)
            if c not in candidates:
                candidates[c] = {"url": t, "anchor": l.get("anchor", ""), "context": l.get("context", ""),
                                 "source_page": l.get("source", ""), "site": site,
                                 "split": splits.get(site, "")}
    per_site = defaultdict(int)
    chosen = []

    def take(keys, pool, limit):
        for k in keys:
            if len(chosen) >= a.n or limit <= 0:
                return
            r = candidates[k]
            if per_site[r["site"]] >= a.per_site:
                continue
            per_site[r["site"]] += 1
            chosen.append(dict(r, pool=pool))
            limit -= 1

    sus = sorted(k for k in suspect if k in candidates)
    rnd.shuffle(sus)
    take(sus, "suspect", a.max_suspect)
    rest = sorted(k for k in candidates if k not in suspect)
    rnd.shuffle(rest)
    take(rest, "other", a.n)
    rnd.shuffle(chosen)       # labeller should not see which pool a link came from first

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for i, r in enumerate(chosen, 1):
            w.writerow({**{c: "" for c in COLUMNS}, **r, "id": i})
    by_pool = defaultdict(int)
    for r in chosen:
        by_pool[r["pool"]] += 1
    print(f"{len(candidates)} distinct links, {len(sus)} suspect; wrote {len(chosen)} rows to {out} "
          f"({dict(by_pool)}; per site {dict(per_site)})", file=sys.stderr)


if __name__ == "__main__":
    main()
