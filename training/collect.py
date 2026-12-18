"""Step 1 (run on your laptop, needs internet): collect raw data from public "stand-in" sites.

We cannot use a real company's intranet, so we collect public sites that look like
one: many pages, many links between them, pages that move over time. Each site in
seeds.txt becomes one "organisation". Splits are made per site later, so the test
sites are never seen during training.

    python training/collect.py --seeds training/seeds.txt --out data/raw --max-pages 400

For every site it writes data/raw/<site>/:
    pages.jsonl     crawled pages (url, final_url, status, title, text)
    links.jsonl     every link on those pages (source, target, anchor text, sentence around it)
    probes.jsonl    replies to made-up addresses on the site  -> "not found" examples
    external.jsonl  one visit to a sample of outbound links    -> parked / login / not found examples
    archive.jsonl   an older Wayback copy of sampled pages     -> "same page, different time" pairs

Polite by default: robots.txt is respected, 1 request per second per host.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import string
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.sitecrawl import Crawler  # noqa: E402


def site_name(url: str) -> str:
    return re.sub(r"[^a-z0-9.]+", "_", urlsplit(url).netloc.lower())


def write(f, obj):
    f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def page_row(pg) -> dict:
    return {"url": pg.url, "final_url": pg.final_url, "status": pg.status, "title": pg.title,
            "text": pg.text, "has_password": pg.has_password, "error": pg.error,
            "fetched_at": time.strftime("%Y%m%d%H%M%S", time.gmtime())}


def random_addresses(pages: list[dict], n: int) -> list[str]:
    """Made-up addresses in folders that really exist on the site (Bar-Yossef et al., 2004)."""
    dirs = sorted({u["final_url"].rsplit("/", 1)[0] + "/" for u in pages if u["status"] == 200})
    random.shuffle(dirs)
    out = []
    for d in (dirs or [])[: n]:
        out.append(d + "".join(random.choices(string.ascii_lowercase, k=18)))
    return out


def wayback_old_copy(crawler: Crawler, url: str, years_back: int = 3) -> dict:
    ts = str(int(time.strftime("%Y")) - years_back) + time.strftime("%m%d")
    try:
        r = crawler.client.get("https://archive.org/wayback/available", params={"url": url, "timestamp": ts})
        snap = (r.json().get("archived_snapshots") or {}).get("closest") or {}
    except Exception:
        return {}
    if not snap.get("available") or not str(snap.get("status", "")).startswith("2"):
        return {}
    raw = f"https://web.archive.org/web/{snap['timestamp']}id_/{url}"
    pg = crawler.get(raw)
    if pg.status != 200 or len(pg.text) < 200:
        return {}
    return {"url": url, "timestamp": snap["timestamp"], "title": pg.title, "text": pg.text}


def collect_site(seed: str, out_dir: Path, max_pages: int, n_probes: int, n_external: int, n_archive: int,
                 delay: float):
    out = out_dir / site_name(seed)
    out.mkdir(parents=True, exist_ok=True)
    if (out / "DONE").exists():
        print(f"skip {seed} (already collected; delete {out / 'DONE'} to redo)")
        return
    crawler = Crawler(delay=delay)
    pages = []
    with open(out / "pages.jsonl", "w", encoding="utf-8") as fp, open(out / "links.jsonl", "w", encoding="utf-8") as fl:
        for pg in crawler.crawl(seed, max_pages=max_pages):
            row = page_row(pg)
            pages.append(row)
            write(fp, row)
            for l in pg.links:
                write(fl, {"source": pg.final_url, "source_title": pg.title, "target": l["url"],
                           "anchor": l["anchor"], "context": l["context"]})
            print(f"  [{len(pages):4d}] {pg.status} {pg.url[:100]}")

    with open(out / "probes.jsonl", "w", encoding="utf-8") as f:
        for u in random_addresses(pages, n_probes):
            if crawler.allowed(u):
                write(f, page_row(crawler.get(u)))

    host = urlsplit(seed).netloc
    outbound = []
    with open(out / "links.jsonl", encoding="utf-8") as fl:
        for line in fl:
            t = json.loads(line)["target"]
            if t.startswith("http") and urlsplit(t).netloc != host:
                outbound.append(t)
    outbound = sorted(set(outbound))
    random.shuffle(outbound)
    with open(out / "external.jsonl", "w", encoding="utf-8") as f:
        for u in outbound[:n_external]:
            try:
                if crawler.allowed(u):
                    write(f, page_row(crawler.get(u)))
            except Exception:
                pass

    good = [p for p in pages if p["status"] == 200 and len(p["text"]) >= 300]
    random.shuffle(good)
    with open(out / "archive.jsonl", "w", encoding="utf-8") as f:
        for p in good[:n_archive]:
            old = wayback_old_copy(crawler, p["final_url"])
            if old:
                write(f, old)
    (out / "DONE").write_text(time.strftime("%Y-%m-%d %H:%M"), encoding="utf-8")
    print(f"done {seed}: {len(pages)} pages")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", default=str(ROOT / "training" / "seeds.txt"))
    ap.add_argument("--out", default=str(ROOT / "data" / "raw"))
    ap.add_argument("--max-pages", type=int, default=400)
    ap.add_argument("--probes", type=int, default=30)
    ap.add_argument("--external", type=int, default=150)
    ap.add_argument("--archive", type=int, default=150)
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=13)
    a = ap.parse_args()
    random.seed(a.seed)
    seeds = [l.split("#")[0].strip() for l in Path(a.seeds).read_text(encoding="utf-8").splitlines()]
    seeds = [s for s in seeds if s]
    if not seeds:
        sys.exit(f"No sites in {a.seeds}. Add one start URL per line.")
    for s in seeds:
        print(f"== {s}")
        collect_site(s, Path(a.out), a.max_pages, a.probes, a.external, a.archive, a.delay)


if __name__ == "__main__":
    main()
