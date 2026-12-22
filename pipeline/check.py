"""Part 2: check each unique URL and give it one status label (rules only)."""
from __future__ import annotations

import os
import random
import re
import socket
import string
import threading
import time
from dataclasses import dataclass, field, asdict
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, quote, unquote

import httpx
from bs4 import BeautifulSoup
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from .snapshots import is_internal

UA = "LinkRotChecker/1.0 (final-year project; document link audit)"
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MAX_BYTES = 400_000
DOC_MAX_BYTES = 25_000_000     # linked PDFs and Office files are read whole (up to this size) so their text is real

# label -> (plain-English name, group)  group: ok / broken / wrong / unknown
LABELS = {
    "OK": ("Working", "ok"),
    "REDIRECT_OK": ("Moved, still correct", "ok"),
    "INVALID_URL": ("Invalid address", "broken"),
    "DNS_FAILURE": ("Site no longer exists", "broken"),
    "CONNECTION_FAILURE": ("Site not responding", "broken"),
    "TIMEOUT": ("Timed out", "broken"),
    "SSL_ERROR": ("Security certificate error", "broken"),
    "HARD_BROKEN": ("Page gone (404/410)", "broken"),
    "SERVER_ERROR": ("Server error", "broken"),
    "LOCAL_MISSING": ("Local file missing", "broken"),
    "BLOCKED": ("Blocked / can't verify", "unknown"),
    "PARKED": ("Parked / for-sale domain", "wrong"),
    "REDIRECT_HOMEPAGE": ("Sent to homepage", "wrong"),
    "REDIRECT_SECTION": ("Sent to a general section", "wrong"),
    "OFF_TOPIC": ("Domain changed, off-topic", "wrong"),
    "SOFT_404": ("Fake page ('not found' shown as OK)", "wrong"),
    "NOT_CHECKED": ("Not checkable (mailto etc.)", "unknown"),
    "OFFLINE": ("Not checked: no internet at the time", "unknown"),
}

# Addresses that answer whenever the internet works. Used only to tell "this site is dead" apart from
# "our own connection is down"; no document link is ever sent to them.
CONNECTIVITY_PROBES = ("https://www.google.com/generate_204", "https://www.cloudflare.com/cdn-cgi/trace",
                       "https://www.msftconnecttest.com/connecttest.txt")
NETWORK_LABELS = {"DNS_FAILURE", "CONNECTION_FAILURE", "TIMEOUT"}

# Ending up at one of these means "sign in first": the page behind it was not seen, so nothing is known about the link.
SIGN_IN_HOSTS = re.compile(r"login\.(microsoftonline\.(com|us)|live\.com|windows\.net)|accounts\.google\.com|"
                           r"[\w.-]+\.(okta|oktapreview|onelogin|auth0)\.com")

NOT_FOUND_WORDS = re.compile(
    r"(page not found|404 not found|error 404|\b404\b.*not found|page (?:you requested )?(?:could not|cannot|can't) be found|"
    r"no longer available|doesn't exist|does not exist|nothing was found|page you are looking for)", re.I)
PARKED_WORDS = re.compile(
    r"(this domain (?:name )?(?:is|may be) for sale|buy this domain|domain (?:is )?for sale|"
    r"domain parking|parked (?:free|domain)|hugedomains|\bsedo\b|afternic|dan\.com|bodis|parkingcrew)", re.I)
CAPTCHA_WORDS = re.compile(r"(captcha|cf-chl|are you a robot|verify you are human|access denied|attention required)", re.I)
OFFTOPIC_WORDS = re.compile(r"(casino|slot gacor|\bslots?\b|poker|betting|judi|togel|viagra|cialis|porn|xxx)", re.I)


@dataclass
class Fetch:
    url: str
    final_url: str = ""
    status: int = 0
    chain: list = field(default_factory=list)   # [(status, url), ...]
    error: str = ""
    title: str = ""
    text: str = ""
    content_type: str = ""
    elapsed: float = 0.0
    last_modified: str = ""
    kind: str = ""          # html / pdf / docx / text / binary
    html: str = ""          # raw HTML (kept only to decide whether a page needs JavaScript)
    rendered: bool = False  # text came from a real browser
    js_shell: bool = False  # page needs JavaScript to show anything, and no browser was available


@dataclass
class CheckResult:
    key: str
    url: str
    label: str
    name: str
    group: str
    rule: str
    confidence: str
    final_url: str = ""
    status: int = 0
    chain: list = field(default_factory=list)
    title: str = ""
    archive: dict = field(default_factory=dict)   # {url, timestamp, title, title_sim, text_sim}
    probe: dict = field(default_factory=dict)
    elapsed: float = 0.0

    def to_dict(self):
        return asdict(self)


# ---------------------------------------------------------------- text utils

def kind_of(ctype: str, url: str, head: bytes) -> str:
    """html / pdf / docx / text / binary, from the content type, the first bytes and the address."""
    c = (ctype or "").lower()
    path = (urlsplit(url).path or "").lower() if url else ""
    if head.startswith(b"%PDF") or "application/pdf" in c:
        return "pdf"
    if "wordprocessingml" in c or (head.startswith(b"PK") and path.endswith(".docx")):
        return "docx"
    if "html" in c or "xml" in c:
        return "html"
    if c.startswith("text/") or "json" in c or "javascript" in c:
        return "text"
    if c.startswith(("image/", "audio/", "video/", "font/")) or "zip" in c or "octet-stream" in c:
        return "binary"
    return "html" if head.lstrip()[:1] == b"<" else "text"


def document_title_text(buf: bytes, kind: str) -> tuple[str, str]:
    """Title and text of a linked PDF or Word file, so it can be compared like a web page."""
    try:
        if kind == "pdf":
            import pymupdf
            with pymupdf.open(stream=buf, filetype="pdf") as doc:
                text = " ".join(doc[i].get_text() for i in range(min(len(doc), 30)))
                title = (doc.metadata or {}).get("title") or ""
        else:
            import io
            import docx
            d = docx.Document(io.BytesIO(buf))
            text = " ".join(p.text for p in d.paragraphs)
            title = d.core_properties.title or ""
        text = re.sub(r"\s+", " ", text).strip()
        if not title.strip():
            title = text[:120]
        return title.strip(), text[:20000]
    except Exception:
        return "", ""


def html_title_text(body: str, ctype: str) -> tuple[str, str]:
    if "html" not in ctype and not body.lstrip().startswith("<"):
        return "", body[:20000]
    soup = BeautifulSoup(body, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ")).strip()
    return title, text[:20000]


def title_sim(a: str, b: str) -> float:
    a, b = (a or "").lower().strip(), (b or "").lower().strip()
    if not a or not b:
        return 0.0
    return round(SequenceMatcher(None, a, b).ratio(), 3)


def text_sim(a: str, b: str) -> float:
    """TF-IDF cosine between two texts (classical term weighting, no trained model)."""
    if not a or not b or len(a) < 20 or len(b) < 20:
        return 0.0
    try:
        m = TfidfVectorizer(stop_words="english").fit_transform([a, b])
        return round(float(cosine_similarity(m[0], m[1])[0][0]), 3)
    except ValueError:
        return 0.0


def shingles(t: str, k: int = 5) -> set:
    w = re.findall(r"\w+", (t or "").lower())
    return {" ".join(w[i:i + k]) for i in range(max(0, len(w) - k + 1))}


def jaccard(a: str, b: str) -> float:
    sa, sb = shingles(a), shingles(b)
    if not sa or not sb:
        return 1.0 if (a or "").strip() == (b or "").strip() else 0.0
    return len(sa & sb) / len(sa | sb)


def host_of(u: str) -> str:
    try:
        return (urlsplit(u).hostname or "").lower()
    except ValueError:
        return ""


def reg_domain(u: str) -> str:
    h = host_of(u)
    if re.match(r"^\d+\.\d+\.\d+\.\d+$", h) or "." not in h:
        return h
    parts = h.split(".")
    # small heuristic for 2-level suffixes like co.uk / edu.pk / ac.in
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in {"co", "ac", "edu", "gov", "org", "com", "net"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def path_of(u: str) -> str:
    try:
        return urlsplit(u).path or "/"
    except ValueError:
        return "/"


def is_root_path(p: str) -> bool:
    p = p.rstrip("/").lower()
    return p in ("", "/index.html", "/index.htm", "/index.php", "/default.aspx", "/home", "/en", "/en-us")


# ---------------------------------------------------------------- fetching

# Cloud metadata endpoints. A document could contain a link to one of these; when LinkGuard runs on a cloud
# server, fetching it could expose the server's credentials (SSRF). They are never fetched, even after a redirect.
BLOCKED_HOSTS = {"169.254.169.254", "metadata.google.internal", "metadata", "100.100.100.200", "fd00:ec2::254",
                 "169.254.170.2"}


class BlockedHost(Exception):
    pass


class _LRU:
    """Small thread-safe LRU so a scan of 100k links does not keep 100k page bodies in memory."""

    def __init__(self, size: int):
        from collections import OrderedDict
        self.size, self.d, self.lock = size, OrderedDict(), threading.Lock()

    def __contains__(self, k):
        with self.lock:
            return k in self.d

    def __getitem__(self, k):
        with self.lock:
            self.d.move_to_end(k)
            return self.d[k]

    def get(self, k, default=None):
        with self.lock:
            if k not in self.d:
                return default
            self.d.move_to_end(k)
            return self.d[k]

    def pop(self, k, default=None):
        with self.lock:
            return self.d.pop(k, default)

    def __setitem__(self, k, v):
        with self.lock:
            self.d[k] = v
            self.d.move_to_end(k)
            while len(self.d) > self.size:
                self.d.popitem(last=False)

class Checker:
    def __init__(self, timeout_read=10.0, retries=1, wayback_base="https://archive.org",
                 wayback_web="https://web.archive.org", per_host=2, use_wayback=True,
                 snapshots=None, private=False, internal_domains=(), models=None,
                 check_network=True, connectivity_probes=None, offline_wait=60.0, guard=None, renderer=None,
                 libraries=(), scope: Path | None = None):
        """check_network: before calling a site dead because it cannot be reached, make sure our own
        connection works (connectivity_probes, or any other site answering a moment ago). If it does not,
        wait up to offline_wait seconds for it to come back, then give up with label OFFLINE (never cached).
        guard: pipeline.netguard.AddressGuard that refuses private/internal addresses (shared servers).
        renderer: pipeline.render.Renderer for pages that only show content after running JavaScript.
        libraries: connected SharePoint / Google Drive libraries (team/connections.py: LibraryLinks). They answer for
        their own addresses, which a visitor who is not signed in could not open.
        scope: set when the scanned folder is a copy of such a library: links between its documents are only looked up
        inside this folder, because the rest of this computer has nothing to do with them."""
        self.timeout = httpx.Timeout(connect=5.0, read=timeout_read, write=5.0, pool=30.0)
        self.retries = retries
        self.wayback_base = wayback_base.rstrip("/")
        self.wayback_web = wayback_web.rstrip("/")
        self.use_wayback = use_wayback
        self.snapshots = snapshots              # SnapshotStore or None
        self.private = private                  # True: never call an outside service
        self.internal_domains = tuple(internal_domains)
        self.models = models                    # pipeline.models.Models or None
        self._wb_is_local = host_of(self.wayback_base) in ("localhost", "127.0.0.1")
        self.per_host = per_host
        self._host_locks: dict[str, threading.Semaphore] = {}
        self._lock = threading.Lock()
        self._cache = _LRU(4000)
        self._wb_cache: dict[str, dict] = {}
        self._dead_hosts: dict[str, str] = {}   # host -> error, so a dead site is only waited on once
        self.check_network = check_network
        if connectivity_probes is None:
            connectivity_probes = () if private else CONNECTIVITY_PROBES
        self.connectivity_probes = tuple(connectivity_probes)
        self.offline_wait = offline_wait
        self._net_lock = threading.Lock()
        self._net_state: tuple[bool, float] | None = None   # (ok, when checked)
        self._last_answer = 0.0                              # last time any server answered us
        self.offline_seen = 0
        self.guard = guard
        self.renderer = renderer
        self.libraries = tuple(libraries)
        self.scope = scope
        hooks = {"request": [guard.check_request]} if guard is not None else {}
        self.client = httpx.Client(headers={"User-Agent": UA, "Accept": "*/*"},
                                   timeout=self.timeout, follow_redirects=False, verify=True,
                                   event_hooks=hooks, transport=guard.transport() if guard is not None else None)

    # ------------------------------------------------------------ is OUR connection working?

    def network_ok(self) -> bool:
        """True when this machine can reach the internet (or the intranet, in private mode) right now."""
        if not self.check_network:
            return True
        if time.time() - self._last_answer < 10:
            return True
        with self._net_lock:
            if self._net_state is not None:
                ok, when = self._net_state
                if time.time() - when < (30 if ok else 3):
                    return ok
            if not self.connectivity_probes:
                # nothing we may call: only "some server answered in the last minute" can prove it is up
                ok = time.time() - self._last_answer < 60 or self._last_answer == 0.0
            else:
                ok = False
                for u in self.connectivity_probes:
                    try:
                        httpx.get(u, timeout=4.0, follow_redirects=False)
                        ok = True
                        break
                    except Exception:
                        continue
            self._net_state = (ok, time.time())
            return ok

    def wait_for_network(self) -> bool:
        """Wait (up to offline_wait seconds) for the connection to come back."""
        deadline = time.time() + self.offline_wait
        while time.time() < deadline:
            time.sleep(min(5.0, max(0.0, deadline - time.time())))
            with self._net_lock:
                self._net_state = None
            if self.network_ok():
                return True
        return False

    def forget(self, url: str):
        """Drop what we remember about a URL and its host (used when the network came back)."""
        try:
            sp = urlsplit(url)
            self._dead_hosts.pop(f"{sp.scheme}://{sp.netloc}".lower(), None)
        except ValueError:
            pass
        for ua in (None, BROWSER_UA):
            self._cache.pop((url, ua))

    def _sem(self, host):
        with self._lock:
            if host not in self._host_locks:
                n = 4 if "archive.org" in host else self.per_host
                self._host_locks[host] = threading.Semaphore(n)
            return self._host_locks[host]

    def fetch(self, url: str, ua: str | None = None, max_hops: int = 15) -> Fetch:
        ck = (url, ua)
        hit = self._cache.get(ck)
        if hit is not None:
            return hit
        f = Fetch(url=url)
        try:
            sp = urlsplit(url)
            host = f"{sp.scheme}://{sp.netloc}".lower()
        except ValueError:
            host = url
        if host in self._dead_hosts:
            f.error = self._dead_hosts[host]
            self._cache[ck] = f
            return f
        t0 = time.time()
        attempt = 0
        while True:
            try:
                f = self._fetch_once(url, ua, max_hops)
            except Exception as e:  # classified below
                f = Fetch(url=url, error=type(e).__name__ + ": " + str(e)[:200])
            transient = (f.error and ("Timeout" in f.error or "Connect" in f.error and "Name" not in f.error)) \
                or f.status in (429, 502, 503, 504)
            if transient and attempt < self.retries:
                attempt += 1
                # "too many requests": back off longer so the retry is not refused again
                time.sleep((5.0 if f.status == 429 else 1.0) * attempt)
                continue
            break
        f.elapsed = round(time.time() - t0, 2)
        dns = any(x in f.error for x in ("Name or service", "getaddrinfo", "nodename", "11001", "No address", "Temporary failure"))
        if f.status:
            self._last_answer = time.time()
        if f.kind == "html" and f.html:
            from .render import needs_js
            if needs_js(f.kind, f.status, f.html, f.text):
                rr = self.renderer.render(f.final_url or url) if self.renderer is not None else None
                if rr is not None and rr.ok and rr.text:
                    f.title, f.text, f.rendered = rr.title or f.title, rr.text, True
                    if rr.final_url and rr.final_url != f.final_url:   # the page moved itself with JavaScript
                        f.chain.append([rr.status or 200, rr.final_url])
                        f.final_url = rr.final_url
                else:
                    f.js_shell = True
            f.html = ""
        if f.error and ("ConnectTimeout" in f.error or ("ConnectError" in f.error and dns)) and self.network_ok():
            self._dead_hosts[host] = f.error
        self._cache[ck] = f
        return f

    def _fetch_once(self, url, ua, max_hops):
        f = Fetch(url=url)
        cur = url
        headers = {"User-Agent": ua} if ua else {}
        for _ in range(max_hops):
            host = host_of(cur)
            if host in BLOCKED_HOSTS:
                raise BlockedHost(f"refused to fetch cloud metadata address {host}")
            with self._sem(host):
                with self.client.stream("GET", cur, headers=headers) as r:
                    f.chain.append([r.status_code, cur])
                    if r.is_redirect and r.headers.get("location"):
                        cur = str(r.url.join(r.headers["location"]))
                        continue
                    f.status = r.status_code
                    f.final_url = str(r.url)
                    f.content_type = r.headers.get("content-type", "")
                    f.last_modified = r.headers.get("last-modified", "")
                    chunks, size, limit, kind = [], 0, MAX_BYTES, None
                    for chunk in r.iter_bytes():
                        if kind is None:
                            kind = kind_of(f.content_type, str(r.url), chunk[:8])
                            if kind in ("pdf", "docx"):
                                limit = DOC_MAX_BYTES
                            elif kind == "binary":
                                break       # images, archives...: the status is all we need
                        chunks.append(chunk)
                        size += len(chunk)
                        if size > limit:
                            break
                    buf = b"".join(chunks)
                    kind = kind or kind_of(f.content_type, str(r.url), buf[:8])
                    f.kind = kind
                    if kind in ("pdf", "docx"):
                        f.title, f.text = document_title_text(buf, kind)
                    elif kind == "binary":
                        f.title, f.text = "", ""
                    else:
                        body = buf.decode(r.encoding or "utf-8", errors="replace")
                        f.title, f.text = html_title_text(body, "html" if kind == "html" else f.content_type)
                        if kind == "html":
                            f.html = body if len(body) < 200_000 else body[:200_000]
                    return f
        f.error = "TooManyRedirects"
        f.final_url = cur
        return f

    # ------------------------------------------------------------ reference copy of the original

    def outside_allowed(self, url: str) -> bool:
        """May this address be sent to the archive service? Never in private mode, never for internal hosts."""
        if self._wb_is_local:           # demo: the "archive" runs on this machine
            return True
        if self.private:
            return False
        return not is_internal(url, self.internal_domains) and not self.library_of(url)

    def library_of(self, url: str) -> list:
        """The connected libraries this address may belong to."""
        try:
            return [lib for lib in self.libraries if lib.owns(url)]
        except ValueError:               # not a real address
            return []

    def reference(self, url: str, timestamp: str = "") -> dict:
        """Best copy of the page as the author linked it: our own snapshot first, archive.org second."""
        if self.snapshots is not None:
            ref = self.snapshots.reference(url, timestamp)
            if ref:
                return ref
        if not self.outside_allowed(url):
            return {}
        out = self.wayback(url, timestamp)
        if out.get("ok"):
            out.setdefault("origin", "wayback")
        return out

    def remember(self, url: str, f: "Fetch"):
        """Save a healthy page in the local snapshot store."""
        if self.snapshots is not None and f.status == 200 and f.text:
            try:
                self.snapshots.save(url, f.title, f.text, f.status)
            except Exception:
                pass

    def wayback(self, url: str, timestamp: str = "") -> dict:
        """Closest archived copy (Wayback Availability API) + its title/text."""
        if not self.use_wayback:
            return {}
        ck = url + "|" + timestamp
        if ck in self._wb_cache:
            return self._wb_cache[ck]
        out = {}
        try:
            r = self.client.get(f"{self.wayback_base}/wayback/available",
                                params={"url": url, "timestamp": timestamp or "2010"}, timeout=20)
            snap = (r.json().get("archived_snapshots") or {}).get("closest") or {}
            if snap.get("available") and str(snap.get("status", "200")).startswith("2"):
                ts = snap["timestamp"]
                raw = f"{self.wayback_web}/web/{ts}id_/{url}"
                page = self.fetch(raw)
                out = {"url": snap["url"], "raw_url": raw, "timestamp": ts,
                       "title": page.title, "text": page.text, "ok": page.status == 200}
        except Exception as e:
            out = {"error": type(e).__name__}
        self._wb_cache[ck] = out
        return out

    # ------------------------------------------------------------ soft-404 probe

    def probe(self, url: str) -> Fetch:
        """Bar-Yossef et al. (WWW 2004): request a random page in the same directory."""
        p = urlsplit(url)
        base = p.path.rsplit("/", 1)[0] + "/"
        rnd = "".join(random.choices(string.ascii_lowercase, k=25))
        return self.fetch(urlunsplit((p.scheme, p.netloc, base + rnd, "", "")))


# ---------------------------------------------------------------- classify

def classify(ck: Checker, key: str, url: str, ltype: str, doc_dir: str = "", doc_date: str = "",
             light: bool = False) -> CheckResult:
    """light=True (used for replacement candidates): skip the random-URL probe and archive lookup."""
    def res(label, rule, conf, f: Fetch | None = None, **kw):
        name, group = LABELS[label]
        r = CheckResult(key=key, url=url, label=label, name=name, group=group, rule=rule, confidence=conf)
        if f:
            r.final_url, r.status, r.chain, r.title, r.elapsed = f.final_url, f.status, f.chain, f.title, f.elapsed
        for k, v in kw.items():
            setattr(r, k, v)
        return r

    if ltype in ("mailto", "internal", "other"):
        return res("NOT_CHECKED", f"{ltype} link: recorded, not fetched", "n/a")
    if ltype == "local_file":
        p, host = local_path(url), share_host(url)
        target = local_target(url, doc_dir, ck.scope)
        if ck.scope is not None and not _is_below(target, ck.scope):
            return res("NOT_CHECKED", "leads out of the connected library, so it was not checked", "n/a")
        if host and ck.guard is not None and not ck.guard.share_allowed(host):
            # looking at \\server\share makes Windows sign in to that server with LinkGuard's own account,
            # which an uploaded document could use to collect its password hash
            return res("BLOCKED", f"network share on {host}: not opened on a shared server "
                                  "(add it to allowed_roots or allow_private_hosts)", "unknown")
        if target.exists() or ck.scope is not None and _in_any_case(target, ck.scope):
            return res("OK", f"local file exists: {target.name}", "high")
        return res("LOCAL_MISSING", f"local file not found: {p}", "high")

    try:
        sp = urlsplit(url)
        sp.port                          # raises for "http://a.example:abc/"
    except ValueError:
        sp = None
    if sp is None or not sp.scheme or not sp.hostname or " " in url:
        return res("INVALID_URL", "address cannot be parsed or has no host", "high")

    for lib in ck.library_of(url):
        found = lib.look(url)
        if found:
            return res(found[0], found[1], "high")

    f = ck.fetch(url)
    if f.error and _network_error(f.error) and not ck.network_ok():
        # our own connection is down: a dead-looking site proves nothing. Wait for it, then try once more.
        ck.offline_seen += 1
        if not ck.wait_for_network():
            return res("OFFLINE", "this computer had no working internet connection, so the link was not judged",
                       "n/a", f)
        ck.forget(url)
        f = ck.fetch(url)
    err = f.error
    if err:
        if err.startswith("BlockedHost"):
            return res("BLOCKED", "cloud metadata address: never fetched (security rule)", "high", f)
        if err.startswith("BlockedAddress"):
            return res("BLOCKED", "private or internal address: not fetched on a shared server (security rule)",
                       "high", f)
        if "ConnectError" in err and ("Name or service" in err or "getaddrinfo" in err or "nodename" in err
                                      or "No address" in err or "11001" in err or "Temporary failure" in err):
            return res("DNS_FAILURE", "domain name does not resolve", "high", f)
        if "Timeout" in err:
            return res("TIMEOUT", "no response within the time limit (after retry)", "medium", f)
        if "SSL" in err or "CERTIFICATE" in err.upper():
            return res("SSL_ERROR", "security certificate or handshake failed", "medium", f)
        if "TooManyRedirects" in err:
            return res("HARD_BROKEN", "redirect loop / too many redirects", "high", f)
        try:
            socket.getaddrinfo(sp.hostname, None)
        except OSError:
            return res("DNS_FAILURE", "domain name does not resolve", "high", f)
        return res("CONNECTION_FAILURE", f"connection failed ({err.split(':')[0]})", "medium", f)

    body_probe = (f.title + " " + f.text[:3000])
    if f.status in (404, 410):
        return res("HARD_BROKEN", f"server returned {f.status}", "high", f)
    if f.status in (401, 403, 429, 451) or CAPTCHA_WORDS.search(body_probe[:1500]):
        f2 = ck.fetch(url, ua=BROWSER_UA)
        if f2.status == 200 and not CAPTCHA_WORDS.search((f2.title + f2.text[:1500])):
            f = f2  # a browser-like visit works: continue with that result
        else:
            return res("BLOCKED", f"site refused automated check (HTTP {f.status}); needs a person", "unknown", f)
    if f.status >= 500:
        return res("SERVER_ERROR", f"server error {f.status}", "medium", f)
    if not (200 <= f.status < 300):
        return res("HARD_BROKEN", f"unexpected status {f.status}", "medium", f)

    if SIGN_IN_HOSTS.fullmatch(host_of(f.final_url)) and host_of(f.final_url) != host_of(url):
        return res("BLOCKED", "only opens after signing in; needs a person", "unknown", f)

    if f.js_shell:
        return res("BLOCKED", "page is drawn by JavaScript and no browser was available to read it "
                   "(install Playwright and set render_js)", "unknown", f)

    redirected = len(f.chain) > 1
    orig_path, final_path = path_of(url), path_of(f.final_url)
    changed_domain = reg_domain(url) != reg_domain(f.final_url)

    if PARKED_WORDS.search(body_probe):
        return res("PARKED", "page shows domain-for-sale / parking text", "high", f)

    if redirected and not is_root_path(orig_path) and is_root_path(final_path):
        return res("REDIRECT_HOMEPAGE", f"deep link redirected to the site's front page ({host_of(f.final_url)})", "high", f)

    if redirected and not changed_domain and not is_root_path(final_path):
        o, n = orig_path.rstrip("/"), final_path.rstrip("/")
        if n and o.startswith(n + "/") and o != n:
            return res("REDIRECT_SECTION", "redirected to a parent/section page, not the specific page", "medium", f)

    if NOT_FOUND_WORDS.search(f.title) or (len(f.text) < 2000 and NOT_FOUND_WORDS.search(f.text[:600])):
        return res("SOFT_404", "page says 'not found' but server reports success", "high", f)

    # random-URL probe (soft-404 test) for non-root pages
    probe_info = {}
    if not is_root_path(orig_path) and not light:
        pr = ck.probe(url)
        probe_info = {"url": pr.chain[0][1] if pr.chain else "", "status": pr.status}
        if pr.status == 200 and pr.final_url and (pr.final_url == f.final_url or jaccard(pr.text, f.text) >= 0.9):
            probe_info["similarity"] = round(jaccard(pr.text, f.text), 3)
            return res("SOFT_404", "a made-up address on this site returns the same page", "high", f, probe=probe_info)
        if pr.status == 200:
            probe_info["similarity"] = round(jaccard(pr.text, f.text), 3)

    # compare with the archived original when the link moved to another domain,
    # or when there is any redirect (cheap insurance)
    arch = {}
    if (redirected or changed_domain) and not light:
        arch = ck.reference(url, doc_date)
        if arch.get("ok"):
            arch["title_sim"] = title_sim(arch["title"], f.title)
            arch["text_sim"] = text_sim(arch["text"], f.text)
    if changed_domain and (OFFTOPIC_WORDS.search(body_probe[:4000]) and not OFFTOPIC_WORDS.search(arch.get("text", "")[:4000])):
        return res("OFF_TOPIC", f"now on a different domain ({host_of(f.final_url)}) with unrelated content", "high", f,
                   archive=_slim(arch), probe=probe_info)
    if changed_domain and arch.get("ok") and arch["title_sim"] < 0.5 and arch["text_sim"] < 0.2:
        return res("OFF_TOPIC", f"now on a different domain ({host_of(f.final_url)}); does not match the archived page",
                   "medium", f, archive=_slim(arch), probe=probe_info)
    # trained page-state model: a second opinion on pages the rules call healthy
    if ck.models is not None and ck.models.page_state is not None and not light:
        ps = ck.models.page_state.predict(f.title, f.text)
        probe_info["page_state"] = ps
        if ps["label"] != "ok" and ps["prob"] >= ck.models.page_state.threshold:
            lab = {"not_found": "SOFT_404", "parked": "PARKED"}.get(ps["label"])
            if lab:
                return res(lab, f"trained page-state model: looks like a '{ps['label']}' page (p={ps['prob']:.2f})",
                           "medium", f, archive=_slim(arch), probe=probe_info)
            if ps["label"] == "login":
                return res("BLOCKED", f"trained page-state model: login or access wall (p={ps['prob']:.2f})",
                           "unknown", f, archive=_slim(arch), probe=probe_info)
    if redirected:
        ck.remember(f.final_url, f)
        return res("REDIRECT_OK", f"redirected to {host_of(f.final_url)}{final_path}", "medium", f,
                   archive=_slim(arch), probe=probe_info)
    if not light:
        ck.remember(url, f)
    return res("OK", "opens normally, no warning signs", "high", f, probe=probe_info)


def local_path(url: str) -> str:
    """The path in a link to a file, decoded: "D:/a b.docx" for "file:///D:/a%20b.docx", "//server/share/x" for
    "file://server/share/x" and all other ways to write that. A relative path stays relative."""
    p = unquote(url.strip())
    if not p.lower().startswith("file:"):
        return p
    p = p[5:]
    rest = p.lstrip("/\\")
    slashes = len(p) - len(rest)
    if slashes >= 2 and rest.lower().startswith("localhost/"):
        rest, slashes = rest[len("localhost/"):], 3
    if re.match(r"[A-Za-z]:", rest):                     # a Windows drive
        return rest
    return {0: "", 1: "/", 3: "/"}.get(slashes, "//") + rest


def share_host(url: str) -> str:
    """The server name of a link to a Windows network share, or "" for an ordinary path. It judges the decoded path,
    the one that would be opened, because Windows takes /\\server/share and %5C%5Cserver%5Cshare as well."""
    m = re.match(r"[\\/]{2,}([^\\/]+)", local_path(url))
    return m[1] if m else ""


def local_target(url: str, doc_dir: str, scope: Path | None = None) -> Path:
    """The file a relative or file: link points at, from the document's folder. "setup.md#install" and
    "form.pdf?v=2" point at setup.md and form.pdf (unless a file with the full name really exists).
    With a scope, files outside that folder are not even looked at."""
    p = local_path(url)
    full = Path(p) if Path(p).is_absolute() else Path(doc_dir) / p
    # a network share is never touched just to build a key
    if not share_host(url) and (scope is None or _is_below(full, scope)) and full.exists():
        return full
    bare = re.split(r"[#?]", p, maxsplit=1)[0] or p
    return Path(bare) if Path(bare).is_absolute() else Path(doc_dir) / bare


def _is_below(path: Path, folder: Path) -> bool:
    """Is this path inside the folder? Decided by its text alone: nothing on the disk is touched."""
    return Path(os.path.abspath(path)).is_relative_to(os.path.abspath(folder))


def _in_any_case(path: Path, folder: Path) -> bool:
    """SharePoint and Windows open Policies/leave.docx for a link to policies/Leave.docx; Linux would not find it."""
    at = Path(os.path.abspath(folder))
    for part in Path(os.path.abspath(path)).relative_to(at).parts:
        if not (at / part).exists():
            try:
                part = next(p.name for p in at.iterdir() if p.name.casefold() == part.casefold())
            except (OSError, StopIteration):
                return False
        at = at / part
    return True


def _network_error(err: str) -> bool:
    return any(x in err for x in ("ConnectError", "ConnectTimeout", "ReadTimeout", "Timeout", "Name or service",
                                  "getaddrinfo", "nodename", "11001", "No address", "Temporary failure",
                                  "NetworkError", "RemoteProtocolError"))


def _slim(a: dict) -> dict:
    return {k: v for k, v in a.items() if k != "text"}
