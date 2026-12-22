"""Two more places to look for where a page went (added after the first real-link test, 20 Dec 2026).

That test found 0 of 9 known replacements. The misses were pages renamed on the same site
(/product/x -> /products/x) and pages or whole sites that moved to a new address. Neither a small change to
the address nor a search of our own saved pages can find those. Two public, cheap sources can:

  sitemap_candidates  - the site's own sitemap (robots.txt "Sitemap:" lines, else /sitemap.xml). Pages whose
                        last path part matches the broken link's are candidates. Only the site the link points
                        to is contacted, which LinkGuard already does to check the link.
  archived_redirects  - the Wayback Machine also records redirects. If the old address answered with a
                        301/302 the last time it was archived, the place it pointed to is a candidate. Public
                        links only (never in private mode, never for internal hosts).

Both only PROPOSE addresses. Every candidate is still checked against the saved copy of the original page.
"""
from __future__ import annotations

import gzip
import re
import threading
from difflib import SequenceMatcher
from urllib.parse import urlsplit, urlunsplit, unquote

SITEMAP_MAX_BYTES = 15_000_000
SITEMAP_MAX_FILES = 6
SITEMAP_MAX_URLS = 100_000
LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)

_sitemaps: dict[str, list[str]] = {}
_lock = threading.Lock()


def slug(url: str) -> str:
    """Last non-empty path part, lower case, without .html/.htm/.php/.aspx."""
    parts = [p for p in unquote(urlsplit(url).path).split("/") if p]
    if not parts:
        return ""
    return re.sub(r"\.(html?|php|aspx?|jsp)$", "", parts[-1].lower())


def _get(ck, url: str, max_bytes: int = SITEMAP_MAX_BYTES) -> tuple[int, bytes, str]:
    """Plain GET through the checker's client (same politeness limits); returns status, body, final URL."""
    from .check import host_of
    with ck._sem(host_of(url)):
        with ck.client.stream("GET", url, follow_redirects=True) as r:
            buf = b""
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > max_bytes:
                    break
            return r.status_code, buf, str(r.url)


def _text(body: bytes) -> str:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            return ""
    return body.decode("utf-8", "replace")


def site_urls(ck, url: str) -> list[str]:
    """All page addresses in the site's sitemap(s), cached per scheme+host. Empty if there is none."""
    p = urlsplit(url)
    base = f"{p.scheme}://{p.netloc}"
    with _lock:
        if base in _sitemaps:
            return _sitemaps[base]
    urls: list[str] = []
    try:
        maps = []
        st, body, _ = _get(ck, base + "/robots.txt", 500_000)
        if st == 200:
            maps = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", _text(body))
        maps = maps or [base + "/sitemap.xml"]
        seen, todo = set(), list(maps)
        while todo and len(seen) < SITEMAP_MAX_FILES and len(urls) < SITEMAP_MAX_URLS:
            sm = todo.pop(0)
            if sm in seen:
                continue
            seen.add(sm)
            st, body, _ = _get(ck, sm)
            if st != 200:
                continue
            xml = _text(body)
            locs = LOC.findall(xml)
            if "<sitemapindex" in xml[:2000].lower():
                # child sitemaps: prefer the ones whose name shares words with the broken link's path
                words = set(re.findall(r"[a-z0-9]+", p.path.lower()))
                locs.sort(key=lambda u: -len(words & set(re.findall(r"[a-z0-9]+", u.lower()))))
                todo.extend(locs)
            else:
                urls.extend(locs[: SITEMAP_MAX_URLS - len(urls)])
    except Exception:
        urls = []
    with _lock:
        _sitemaps[base] = urls
    return urls


def sitemap_candidates(ck, url: str, k: int = 4) -> list[str]:
    """Sitemap pages whose last path part is the same as (or very close to) the broken link's."""
    s = slug(url)
    if not s or len(s) < 3:
        return []
    want_parts = [x for x in urlsplit(url).path.lower().split("/") if x]
    scored = []
    for u in site_urls(ck, url):
        if u.rstrip("/") == url.rstrip("/"):
            continue
        su = slug(u)
        if not su:
            continue
        r = 1.0 if su == s else SequenceMatcher(None, su, s).ratio()
        if r < 0.85:
            continue
        parts = [x for x in urlsplit(u).path.lower().split("/") if x]
        shared = len(set(parts) & set(want_parts))           # more shared folders = more likely the same place
        scored.append((r, shared, -len(u), u))
    scored.sort(reverse=True)
    return [u for *_, u in scored[:k]]


WB_TARGET = re.compile(r"/web/\d+(?:[a-z]{2}_)?/(.+)$")


def archived_redirects(ck, url: str, k: int = 2) -> list[str]:
    """Where the old address redirected to, according to the Wayback Machine's latest redirect captures."""
    if not ck.use_wayback or not ck.outside_allowed(url):
        return []
    out = []
    try:
        r = ck.client.get(f"{ck.wayback_web}/cdx/search/cdx",
                          params={"url": url, "output": "json", "fl": "timestamp,original,statuscode",
                                  "filter": "statuscode:30[12378]", "limit": "-5"}, timeout=20)
        rows = r.json()[1:] if r.status_code == 200 and r.text.strip().startswith("[") else []
        for ts, original, _ in reversed(rows):                 # newest first
            raw = f"{ck.wayback_web}/web/{ts}id_/{original}"
            rr = ck.client.get(raw, follow_redirects=False, timeout=20)
            loc = rr.headers.get("location", "")
            m = WB_TARGET.search(loc)
            target = m.group(1) if m else loc
            if target.startswith(("http://", "https://")) and target.rstrip("/") != url.rstrip("/") \
                    and target not in out:
                out.append(target)
            if len(out) >= k:
                break
    except Exception:
        return out
    return out
