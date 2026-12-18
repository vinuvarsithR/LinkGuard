"""Parts 3-4: find replacement candidates and verify them against the archived original.

No trained model. Verification = title similarity (difflib), text similarity
(TF-IDF cosine), same-site check and fake-page checks.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, unquote
import datetime as dt

from .check import (Checker, CheckResult, classify, title_sim, text_sim, reg_domain, host_of, LABELS)

SOURCE_PRIOR = {
    "permanent_redirect": 0.9,
    "url_variant": 0.8,
    "local_file": 0.8,
    "wayback": 0.5,
}
SOURCE_NAME = {
    "permanent_redirect": "Site's own permanent redirect",
    "url_variant": "Small change to the address",
    "local_file": "Same file found elsewhere in the folder",
    "wayback": "Archived copy (Wayback Machine)",
}
VETO_LABELS = {"SOFT_404", "REDIRECT_HOMEPAGE", "PARKED", "OFF_TOPIC", "REDIRECT_SECTION"}


@dataclass
class Candidate:
    url: str
    source: str
    source_name: str
    status_label: str = ""
    status_name: str = ""
    title: str = ""
    title_sim: float = 0.0
    text_sim: float = 0.0
    same_site: bool = False
    fresh: float = 1.0
    veto: str = ""
    score: float = 0.0
    bucket: str = ""          # AUTO / SUGGEST / MANUAL
    reasons: list = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


# ---------------------------------------------------------------- candidates

def url_variants(url: str) -> list[str]:
    p = urlsplit(url)
    host, path = p.netloc, p.path or "/"
    out = []
    schemes = [p.scheme, "https" if p.scheme == "http" else "http"]
    hosts = [host, host[4:] if host.startswith("www.") else "www." + host]
    paths = [path]
    if path.endswith("/"):
        paths += [path.rstrip("/") or "/", path + "index.html"]
    else:
        last = path.rsplit("/", 1)[-1]
        paths.append(path + "/")
        if last.endswith((".html", ".htm")):
            paths.append(path.rsplit(".", 1)[0])
            paths.append(path.rsplit("/", 1)[0] + "/")
        elif "." not in last:
            paths.append(path + ".html")
        if path != path.lower():
            paths.append(path.lower())
    for s in schemes:
        for h in hosts:
            for pa in paths:
                u = urlunsplit((s, h, pa, p.query, ""))
                if u != url and u not in out:
                    out.append(u)
    return out[:10]


def find_local(name: str, root: Path) -> list[Path]:
    name = Path(unquote(name)).name.lower()
    files = [p for p in root.rglob("*") if p.is_file() and "_backup" not in p.parts and "_output" not in p.parts]
    exact = [p for p in files if p.name.lower() == name]
    if exact:
        return exact[:3]
    scored = sorted(((SequenceMatcher(None, p.name.lower(), name).ratio(), p) for p in files), reverse=True)
    return [p for s, p in scored[:3] if s >= 0.85]


# ---------------------------------------------------------------- verify + score

def freshness(last_modified: str) -> float:
    if not last_modified:
        return 1.0
    try:
        d = parsedate_to_datetime(last_modified)
        return 1.0 if (dt.datetime.now(dt.timezone.utc) - d).days < 730 else 0.5
    except Exception:
        return 1.0


def score_candidate(c: Candidate) -> Candidate:
    prior = SOURCE_PRIOR.get(c.source, 0.3)
    c.score = round(40 * c.text_sim + 20 * c.title_sim + 15 * (1 if c.same_site else 0)
                    + 15 * prior + 10 * c.fresh, 1)
    if c.veto:
        c.score = 0.0
        c.bucket = "MANUAL"
        c.reasons.append(f"Rejected: {c.veto}")
        return c
    certain = (c.source in ("permanent_redirect", "url_variant") and c.same_site
               and c.text_sim >= 0.9 and c.title_sim >= 0.9)
    if c.source == "local_file" and c.title_sim >= 0.99:
        certain = True
    if certain:
        c.bucket = "AUTO"
        c.reasons.append("Rule-certain: same site and content matches the original almost exactly")
    elif c.score >= 60:
        c.bucket = "SUGGEST"
        c.reasons.append("Good match, needs a person to approve")
    else:
        c.bucket = "MANUAL"
        c.reasons.append("Match too weak to suggest")
    return c


def verify_web(ck: Checker, url: str, source: str, original: str, arch: dict, doc_date: str) -> Candidate:
    c = Candidate(url=url, source=source, source_name=SOURCE_NAME[source])
    r: CheckResult = classify(ck, url, url, "web", doc_date=doc_date, light=True)
    c.status_label, c.status_name = r.label, r.name
    c.title = r.title
    if r.group != "ok":
        c.veto = f"candidate itself is '{r.name}'"
        return score_candidate(c)
    f = ck.fetch(url)
    c.fresh = freshness(f.last_modified)
    c.same_site = reg_domain(url) == reg_domain(original)
    if arch.get("ok"):
        c.title_sim = title_sim(arch["title"], f.title)
        c.text_sim = text_sim(arch["text"], f.text)
        c.reasons.append(f"Compared with archived copy from {fmt_ts(arch['timestamp'])}")
    else:
        c.reasons.append("No archived copy to compare with, so content cannot be proven")
    return score_candidate(c)


def fmt_ts(ts: str) -> str:
    try:
        return dt.datetime.strptime(ts[:8], "%Y%m%d").strftime("%d %b %Y")
    except Exception:
        return ts


def remediate(ck: Checker, result: CheckResult, doc_date: str, repo_root: Path, emit=lambda *a, **k: None) -> list[Candidate]:
    """Return candidates sorted best-first for one broken / wrong-place link."""
    cands: list[Candidate] = []
    url = result.url

    # local file links
    if result.label == "LOCAL_MISSING":
        for p in find_local(url, repo_root):
            c = Candidate(url=str(p.relative_to(repo_root)).replace("\\", "/"), source="local_file",
                          source_name=SOURCE_NAME["local_file"], status_label="OK", status_name="Working",
                          title=p.name, same_site=True)
            c.title_sim = round(SequenceMatcher(None, p.name.lower(), Path(unquote(url)).name.lower()).ratio(), 3)
            c.text_sim = 1.0 if c.title_sim >= 0.99 else 0.5
            c.reasons.append(f"File with {'the same' if c.title_sim >= 0.99 else 'a similar'} name found in the folder")
            cands.append(score_candidate(c))
        return sorted(cands, key=lambda c: c.score, reverse=True)

    # 1) the reference: archived original
    arch = ck.wayback(url, doc_date)
    if arch.get("ok"):
        emit("archive", {"key": result.key, "timestamp": arch["timestamp"], "title": arch["title"], "url": arch["url"]})

    # 2) a permanent redirect that already works -> update to final address
    if result.label == "REDIRECT_OK":
        hops = [s for s, _ in result.chain[:-1]]
        src = "permanent_redirect" if hops and all(s in (301, 308) for s in hops) else "url_variant"
        c = verify_web(ck, result.final_url, src, url, arch, doc_date)
        if src != "permanent_redirect":
            c.reasons.append("Temporary redirect (302/307): suggestion only")
            if c.bucket == "AUTO":
                c.bucket = "SUGGEST"
        cands.append(c)
    else:
        # 3) small changes to the address
        if result.label not in ("PARKED", "OFF_TOPIC"):
            variants = url_variants(url)
            host = host_of(url)
            if result.label in ("DNS_FAILURE", "CONNECTION_FAILURE", "TIMEOUT"):
                # the whole host is down: only a different host (www / no-www) can help
                variants = [v for v in variants if host_of(v) != host][:2]
            elif result.label == "SSL_ERROR":
                variants = [v for v in variants if v.startswith("http://")][:2]
            for v in variants[:6]:
                emit("try", {"key": result.key, "url": v})
                c = verify_web(ck, v, "url_variant", url, arch, doc_date)
                if c.status_label in ("OK", "REDIRECT_OK") and not c.veto:
                    cands.append(c)
                    if c.bucket == "AUTO":
                        break

    # 4) the archived copy as a safe fallback
    if arch.get("ok"):
        c = Candidate(url=arch["url"], source="wayback", source_name=SOURCE_NAME["wayback"],
                      status_label="OK", status_name="Archived", title=arch["title"],
                      title_sim=1.0, text_sim=1.0, same_site=False)
        c.reasons.append(f"Exact copy of the original page, saved {fmt_ts(arch['timestamp'])}")
        c = score_candidate(c)
        if c.bucket == "AUTO":
            c.bucket = "SUGGEST"
        c.reasons.append("Archived pages are never auto-applied")
        cands.append(c)

    # best first; live pages beat the archive when they are good enough
    def rank(c: Candidate):
        live_bonus = 5 if c.source != "wayback" and c.bucket in ("AUTO", "SUGGEST") else 0
        return c.score + live_bonus
    return sorted(cands, key=rank, reverse=True)


def decide(cands: list[Candidate]) -> str:
    if not cands:
        return "MANUAL"
    return cands[0].bucket
