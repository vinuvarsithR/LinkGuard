"""Fill the local snapshot store (and so the search index) with an organisation's own pages.

Run on the machine that will host LinkGuard, inside the network:

    python -m pipeline.seed_snapshots https://intranet.example.com/ --max-pages 2000
    python -m pipeline.seed_snapshots https://intranet.example.com/ --store workspace/snapshots.db

Run it again on a schedule (e.g. weekly) so the store always holds a recent,
healthy copy of each page. Those copies are what a broken link is later compared with.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from .sitecrawl import Crawler
from .snapshots import SnapshotStore

ROOT = Path(__file__).resolve().parent.parent


def seed(urls: list[str], store: SnapshotStore, max_pages: int = 500, delay: float = 1.0, quiet: bool = False) -> int:
    crawler = Crawler(delay=delay)
    saved = 0
    for s in urls:
        for pg in crawler.crawl(s, max_pages=max_pages):
            if pg.status == 200 and pg.text:
                if store.save(pg.final_url, pg.title, pg.text):
                    saved += 1
                if pg.url != pg.final_url:
                    store.save(pg.url, pg.title, pg.text)
            if not quiet:
                print(f"{pg.status} {pg.url}")
    return saved


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("seeds", nargs="+", help="start page(s), e.g. https://intranet.example.com/")
    ap.add_argument("--store", default=str(ROOT / "workspace" / "snapshots.db"))
    ap.add_argument("--max-pages", type=int, default=500)
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between requests to one host")
    a = ap.parse_args()
    n = seed(a.seeds, SnapshotStore(a.store), a.max_pages, a.delay)
    print(f"saved {n} new page versions to {a.store}")


if __name__ == "__main__":
    main()
