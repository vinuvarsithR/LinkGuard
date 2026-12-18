"""A small, polite same-site crawler.

Used for two things:
  * filling the local snapshot store / search index with an organisation's own pages
    (python -m pipeline.seed_snapshots), and
  * collecting training data (training/collect.py).

It respects robots.txt, waits between requests to the same host, stays on the
seed's host, and keeps the anchor text + surrounding sentence of every link.
"""
from __future__ import annotations

import re
import time
import urllib.robotparser
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

UA = "LinkGuardResearchBot/1.0 (B.Tech capstone; polite crawler; contact via project page)"
SKIP_EXT = re.compile(r"\.(jpg|jpeg|png|gif|svg|webp|ico|css|js|zip|gz|rar|7z|mp4|mp3|avi|mov|exe|msi|dmg|"
                      r"woff2?|ttf|eot|xml|rss|json|xlsx?|pptx?|docx?|pdf)$", re.I)


@dataclass
class Page:
    url: str
    final_url: str
    status: int
    title: str = ""
    text: str = ""
    links: list = field(default_factory=list)   # [{url, anchor, context}]
    error: str = ""
    has_password: bool = False                   # page contains a password box (login wall)


def canon(u: str) -> str:
    p = urlsplit(u)
    path = p.path or "/"
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), path, p.query, ""))


def sentence_around(text: str, start: int, end: int, width: int = 160) -> str:
    """Same window as pipeline/extract.py uses for links in documents, so training queries
    look like the queries the app builds at run time."""
    from .extract import context_around
    return context_around(text, start, end, width)


def parse_html(base_url: str, html: str) -> tuple[str, str, list]:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for t in soup(["script", "style", "noscript", "template"]):
        t.decompose()
    # mark anchors so we can find the sentence around each one in the flat text
    links = []
    for i, a in enumerate(soup.find_all("a", href=True)):
        href = a["href"].strip()
        if href.startswith(("mailto:", "javascript:", "tel:", "#")):
            continue
        anchor = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        a.insert_before(f" \u2063{i}\u2063 ")
        links.append((i, urljoin(base_url, href).split("#")[0], anchor))
    flat = re.sub(r"\s+", " ", soup.get_text(" ")).strip()
    out = []
    for i, url, anchor in links:
        m = re.search(f"\u2063{i}\u2063", flat)
        ctx = ""
        if m:
            ctx = sentence_around(flat, m.start(), m.end())
            ctx = re.sub("\u2063\\d+\u2063", "", ctx).strip()
        out.append({"url": url, "anchor": anchor, "context": ctx})
    text = re.sub("\u2063\\d+\u2063", "", flat)
    text = re.sub(r"\s+", " ", text).strip()
    return title, text[:20000], out


class Crawler:
    def __init__(self, delay: float = 1.0, timeout: float = 15.0, user_agent: str = UA, verify: bool = True):
        self.delay = delay
        self.client = httpx.Client(headers={"User-Agent": user_agent}, timeout=timeout,
                                   follow_redirects=True, verify=verify)
        self.ua = user_agent
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._last: dict[str, float] = {}

    def allowed(self, url: str) -> bool:
        p = urlsplit(url)
        root = f"{p.scheme}://{p.netloc}"
        if root not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = self.client.get(root + "/robots.txt")
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            except Exception:
                rp.parse([])
            self._robots[root] = rp
        return self._robots[root].can_fetch(self.ua, url)

    def _wait(self, host: str):
        dt = time.time() - self._last.get(host, 0)
        if dt < self.delay:
            time.sleep(self.delay - dt)
        self._last[host] = time.time()

    def get(self, url: str) -> Page:
        host = urlsplit(url).netloc
        self._wait(host)
        try:
            r = self.client.get(url)
        except Exception as e:
            return Page(url=url, final_url=url, status=0, error=type(e).__name__)
        pg = Page(url=url, final_url=str(r.url), status=r.status_code)
        ctype = r.headers.get("content-type", "")
        if "html" in ctype or r.text.lstrip()[:1] == "<":
            html = r.text[:600_000]
            pg.has_password = bool(re.search(r"<input[^>]+type=[\"']?password", html, re.I))
            pg.title, pg.text, pg.links = parse_html(str(r.url), html)
        return pg

    def crawl(self, seed: str, max_pages: int = 300, same_host_only: bool = True, on_page=None):
        """Breadth-first crawl from `seed`. Yields Page objects (status 200 HTML pages and errors)."""
        seed = canon(seed)
        host = urlsplit(seed).netloc
        seen, q, n = {seed}, deque([seed]), 0
        while q and n < max_pages:
            url = q.popleft()
            if not self.allowed(url):
                continue
            pg = self.get(url)
            n += 1
            if on_page:
                on_page(pg)
            yield pg
            if pg.status != 200:
                continue
            for l in pg.links:
                u = canon(l["url"])
                if not u.startswith(("http://", "https://")) or SKIP_EXT.search(urlsplit(u).path):
                    continue
                if same_host_only and urlsplit(u).netloc != host:
                    continue
                if u not in seen:
                    seen.add(u)
                    q.append(u)
