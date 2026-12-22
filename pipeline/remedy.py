"""Parts 3-4: find replacement candidates and verify them against a saved copy of the original.

Reference copy: our own snapshot store first, archive.org second (public links only).
Candidates: site redirect, address variants, moved local file, search over the
organisation's own pages (BM25 + fine-tuned E5, pipeline/index.py), archived copy.
Verification: the trained verifier (pipeline/models.py) when it is installed;
otherwise the original rule score (TF-IDF text + title + same site + source + freshness).
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, unquote
import datetime as dt

from .check import (Checker, CheckResult, classify, title_sim, text_sim, reg_domain, host_of, LABELS)
from .compare import compare_pages, page_facts
from .textfmt import query_text, page_text

SOURCE_PRIOR = {
    "permanent_redirect": 0.9,
    "url_variant": 0.8,
    "local_file": 0.8,
    "repo_search": 0.6,
    "archived_redirect": 0.7,
    "sitemap": 0.6,
    "wayback": 0.5,
}
SOURCE_NAME = {
    "permanent_redirect": "Site's own permanent redirect",
    "url_variant": "Small change to the address",
    "local_file": "Same file found elsewhere in the folder",
    "repo_search": "Found by searching your own pages",
    "archived_redirect": "Where the old address redirected to (Wayback record)",
    "sitemap": "Found in the site's own sitemap",
    "wayback": "Archived copy (Wayback Machine)",
    "library": "Same name found elsewhere in the connected library",
}
COMPARED = 3      # candidates per link that get a stored comparison (the review screen shows a few, not all)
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
    model_prob: float | None = None      # trained verifier: P(same content as the original)
    search_rank: int | None = None       # position in the repository search results
    veto: str = ""
    score: float = 0.0
    bucket: str = ""          # AUTO / SUGGEST / MANUAL
    reasons: list = field(default_factory=list)
    unverified: bool = False  # offered although its content could not be compared (never AUTO)
    ambiguous: bool = False   # one of several files with the same name (README.md, index.html): never AUTO
    original: str = ""        # title of the saved copy it was compared with, so the reviewer can see both
    compare: dict = field(default_factory=dict)   # what the two pages say and how they differ (pipeline/compare.py)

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


_FILE_INDEX: dict[str, tuple[float, dict[str, list[Path]]]] = {}
_FILE_INDEX_LOCK = __import__("threading").Lock()


def _file_index(root: Path, max_age: float = 120.0) -> dict[str, list[Path]]:
    """name (lower case) -> files under root. Built once per folder, not once per missing link,
    so a repository with 100k files and many missing local links is walked only once."""
    import time
    key = str(Path(root).resolve())
    with _FILE_INDEX_LOCK:
        hit = _FILE_INDEX.get(key)
        if hit and time.time() - hit[0] < max_age:
            return hit[1]
        idx: dict[str, list[Path]] = {}
        for p in Path(root).rglob("*"):
            if p.is_file() and "_backup" not in p.parts and "_output" not in p.parts:
                idx.setdefault(p.name.lower(), []).append(p)
        _FILE_INDEX[key] = (time.time(), idx)
        return idx


def forget_files(root: Path):
    """Look at this folder again: a new scan starts, and files may have moved since the last one."""
    with _FILE_INDEX_LOCK:
        _FILE_INDEX.pop(str(Path(root).resolve()), None)


def find_local(name: str, root: Path) -> list[Path]:
    name = Path(unquote(name)).name.lower()
    idx = _file_index(root)
    if name in idx:
        return idx[name][:3]
    scored = sorted(((SequenceMatcher(None, n, name).ratio(), n) for n in idx
                     if abs(len(n) - len(name)) <= max(3, len(name) // 4)), reverse=True)
    return [p for s, n in scored[:3] if s >= 0.85 for p in idx[n][:1]]


# ---------------------------------------------------------------- verify + score

def freshness(last_modified: str) -> float:
    if not last_modified:
        return 1.0
    try:
        d = parsedate_to_datetime(last_modified)
        return 1.0 if (dt.datetime.now(dt.timezone.utc) - d).days < 730 else 0.5
    except Exception:
        return 1.0


def rule_score(c: Candidate) -> float:
    """The original hand-weighted score (kept as the fallback and as the baseline for evaluation)."""
    prior = SOURCE_PRIOR.get(c.source, 0.3)
    return round(40 * c.text_sim + 20 * c.title_sim + 15 * (1 if c.same_site else 0)
                 + 15 * prior + 10 * c.fresh, 1)


def rule_certain(c: Candidate) -> bool:
    if c.source == "local_file":
        return c.title_sim >= 0.99 and not c.ambiguous
    return (c.source in ("permanent_redirect", "url_variant") and c.same_site
            and c.text_sim >= 0.9 and c.title_sim >= 0.9)


def score_with_model(c: Candidate, verifier) -> Candidate:
    """Decision when the trained verifier is on: the rules and the verifier must AGREE.

    Why (20 Dec 2026 run, training/analyze_decisions.py, test sites never seen in training):
      - verifier alone at its validation-chosen auto threshold: 61.5% precision on test (98.2% on validation)
      - rules alone (rule-certain):                              97.8% precision, 68.9% recall
      - rule-certain AND verifier >= suggest threshold:          97.8% precision, 67.9% recall
      - suggestions: rule score >= 60 alone 46.6% precision; with the verifier also agreeing 61.8%
        (wrong suggestions 593 -> 307, missed correct pages 0 -> 20)
    So the verifier never auto-fixes on its own; it removes look-alike pages from the suggestions."""
    certain = rule_certain(c)
    rule = rule_score(c)
    c.score = round(100 * c.model_prob, 1)
    if c.veto:
        c.score, c.bucket = 0.0, "MANUAL"
        c.reasons.append(f"Rejected: {c.veto}")
        return c
    c.reasons.append(f"Trained verifier: {c.model_prob:.0%} likely to be the same content as the original "
                     f"(rule score {rule})")
    agree = c.model_prob >= verifier.suggest_threshold
    if certain and agree and c.source != "wayback":
        c.bucket = "AUTO"
        c.reasons.append("Rule-certain match and the trained verifier agrees")
    elif rule >= 60 and agree:
        c.bucket = "SUGGEST"
        c.reasons.append("Rules and trained verifier both say it matches: needs a person to approve")
    else:
        c.bucket = "MANUAL"
        c.reasons.append("Rules and verifier do not both support this match")
    return c


def score_candidate(c: Candidate) -> Candidate:
    c.score = rule_score(c)
    if c.veto:
        c.score = 0.0
        c.bucket = "MANUAL"
        c.reasons.append(f"Rejected: {c.veto}")
        return c
    if rule_certain(c):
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
        c.original = arch["title"]
        c.title_sim = title_sim(arch["title"], f.title)
        c.text_sim = text_sim(arch["text"], f.text)
        what = "our own saved copy" if arch.get("origin") == "local" else "the archived copy"
        c.reasons.append(f"Compared with {what} from {fmt_ts(arch['timestamp'])}")
    else:
        c.reasons.append("No archived copy to compare with, so content cannot be proven")
    return score_candidate(c)


def fmt_ts(ts: str) -> str:
    try:
        return dt.datetime.strptime(ts[:8], "%Y%m%d").strftime("%d %b %Y")
    except Exception:
        return ts


def remediate(ck: Checker, result: CheckResult, doc_date: str, repo_root: Path, emit=lambda *a, **k: None,
              context: dict | None = None, index=None, search_k: int = 5) -> list[Candidate]:
    """Return candidates sorted best-first for one broken / wrong-place link.

    context: {"anchor", "context", "doc_title"} of one place the link appears (for the search query).
    index:   a pipeline.index.RepoIndex over the organisation's own pages, or None.
    """
    cands: list[Candidate] = []
    url = result.url
    focus = f"{(context or {}).get('anchor', '')} {(context or {}).get('context', '')}"

    # a document of a connected library: only the library can know where it went
    libraries = ck.library_of(url)
    if libraries and result.label != "REDIRECT_OK":
        for address, path in dict.fromkeys(found for lib in libraries for found in lib.moved(url)):
            c = Candidate(url=address, source="library", source_name=SOURCE_NAME["library"], status_label="OK",
                          status_name="Working", title=path.rsplit("/", 1)[-1], title_sim=1.0, same_site=True,
                          bucket="SUGGEST", score=50.0, unverified=True)
            c.reasons = [f"A document with this name is now at {path}",
                         "Unverified: the old document is gone, so there is nothing to compare with; check it by hand"]
            cands.append(c)
        return cands

    # local file links
    if result.label == "LOCAL_MISSING":
        found = find_local(url, repo_root)
        wanted = Path(unquote(url)).name.lower()
        same_name = [p for p in found if p.name.lower() == wanted]
        for p in found:
            c = Candidate(url=str(p.relative_to(repo_root)).replace("\\", "/"), source="local_file",
                          source_name=SOURCE_NAME["local_file"], status_label="OK", status_name="Working",
                          title=p.name, same_site=True)
            c.title_sim = round(SequenceMatcher(None, p.name.lower(), Path(unquote(url)).name.lower()).ratio(), 3)
            c.text_sim = 1.0 if c.title_sim >= 0.99 else 0.5
            c.reasons.append(f"File with {'the same' if c.title_sim >= 0.99 else 'a similar'} name found in the folder")
            if len(same_name) > 1:
                c.ambiguous = True
                c.reasons.append(f"{len(same_name)} files have this name, so a person must pick the right one")
            cands.append(score_candidate(c))
        return sorted(cands, key=lambda c: c.score, reverse=True)

    # 1) the reference: archived original
    arch = ref = ck.reference(url, doc_date)
    if arch.get("ok"):
        emit("archive", {"key": result.key, "timestamp": arch["timestamp"], "title": arch["title"], "url": arch["url"],
                         "origin": arch.get("origin", "wayback")})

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

    # 3b) where did it go? the site's own sitemap, and the redirect the Wayback Machine saw (public links only)
    if result.label not in ("REDIRECT_OK", "PARKED", "OFF_TOPIC") and not any(c.bucket == "AUTO" for c in cands):
        from .discover import sitemap_candidates, archived_redirects, slug
        tried = {url, result.final_url} | {c.url for c in cands}
        found = [(u, "archived_redirect") for u in archived_redirects(ck, url)]
        if result.label not in ("DNS_FAILURE", "CONNECTION_FAILURE", "TIMEOUT", "SSL_ERROR"):
            found += [(u, "sitemap") for u in sitemap_candidates(ck, url)]
            # the link may redirect to another site where the page is now missing: look in that site's sitemap too
            if result.final_url and host_of(result.final_url) not in ("", host_of(url)):
                found += [(u, "sitemap") for u in sitemap_candidates(ck, result.final_url)]
        for u, src in found:
            if u in tried:
                continue
            tried.add(u)
            emit("try", {"key": result.key, "url": u, "via": src})
            c = verify_web(ck, u, src, url, arch, doc_date)
            # A strong lead (the old address's own redirect, or the same page name in the same site's sitemap)
            # is still worth a person's look when its content cannot be compared: the site blocks automated
            # checks, or no saved copy of the original exists. It is offered as an UNVERIFIED suggestion, never AUTO.
            strong = src == "archived_redirect" or (slug(u) == slug(url) and reg_domain(u) == reg_domain(url))
            blocked = c.status_label == "BLOCKED"
            if strong and (blocked or (not arch.get("ok") and c.status_label in ("OK", "REDIRECT_OK"))):
                c.veto, c.unverified, c.bucket, c.score = "", True, "SUGGEST", 50.0
                c.reasons = [r for r in c.reasons if not r.startswith(("Rejected", "Match too weak", "Good match",
                                                                        "Rule-certain"))]
                c.reasons.append("Unverified: " + ("the site blocks automated checks" if blocked else
                                 "no saved copy of the original to compare with") + "; check it by hand")
                cands.append(c)
            elif c.status_label in ("OK", "REDIRECT_OK") and not c.veto and arch.get("ok"):
                cands.append(c)

    # 4) search the organisation's own pages (BM25 + fine-tuned E5)
    if (index is not None and len(index) and arch.get("ok") and result.label != "REDIRECT_OK"
            and not any(c.bucket == "AUTO" for c in cands)):
        ctx = context or {}
        q = query_text(ctx.get("anchor", ""), ctx.get("context", ""), ctx.get("doc_title", ""))
        extra = None
        if arch.get("ok") and index.retriever is not None:
            extra = index.retriever.encode_passages([page_text(arch["title"], arch["text"])])[0]
        if q or extra is not None:
            tried = {url, result.final_url} | {c.url for c in cands}
            hits = index.search(q or arch.get("title", ""), k=search_k, exclude=tried, extra_query_vec=extra)
            for rank, h in enumerate(hits, start=1):
                emit("try", {"key": result.key, "url": h["url"], "via": "search"})
                c = verify_web(ck, h["url"], "repo_search", url, arch, doc_date)
                c.search_rank = rank
                c.reasons.insert(0, f"Search result #{rank} for the link's text and surrounding sentence")
                # without a saved original nothing can prove a search hit is right, so it is not offered
                if c.status_label in ("OK", "REDIRECT_OK") and not c.veto and arch.get("ok"):
                    cands.append(c)

    # 5) trained verifier: re-score live candidates against the reference copy
    verifier = getattr(getattr(ck, "models", None), "verifier", None)
    live = [c for c in cands if c.source not in ("local_file", "wayback") and not c.veto and not c.unverified]
    if verifier is not None and arch.get("ok") and live:
        pages = []
        for c in live:
            f = ck.fetch(c.url)
            pages.append((f.title, f.text))
        for c, p in zip(live, verifier.prob_same((arch["title"], arch["text"]), pages)):
            c.model_prob = round(p, 4)
            c.reasons = [r for r in c.reasons if not r.startswith(("Rule-certain", "Good match", "Match too weak"))]
            score_with_model(c, verifier)
            if c.source == "url_variant" and any("Temporary redirect" in r for r in c.reasons) and c.bucket == "AUTO":
                c.bucket = "SUGGEST"

    # 6) the archived copy as a safe fallback (only a real public archive gives a usable address)
    if arch.get("origin") == "local" and ck.outside_allowed(url) and not any(c.bucket == "AUTO" for c in cands):
        wb = ck.wayback(url, doc_date)
        arch = dict(wb, origin="wayback") if wb.get("ok") else arch
    if arch.get("ok") and arch.get("origin", "wayback") == "wayback":
        c = Candidate(url=arch["url"], source="wayback", source_name=SOURCE_NAME["wayback"],
                      status_label="OK", status_name="Archived", title=arch["title"],
                      title_sim=1.0, text_sim=1.0, same_site=False)
        c.reasons.append(f"Exact copy of the original page, saved {fmt_ts(arch['timestamp'])}")
        c = score_candidate(c)
        if c.bucket == "AUTO":
            c.bucket = "SUGGEST"
        c.reasons.append("Archived pages are never auto-applied")
        cands.append(c)

    # best first: decision level, then a working page before the archive copy, then score.
    # (rule scores and model probabilities are on different scales, so the score only breaks ties)
    level = {"AUTO": 2, "SUGGEST": 1, "MANUAL": 0}

    def rank(c: Candidate):
        return (level.get(c.bucket, 0), not c.unverified, c.source != "wayback", c.score)
    cands.sort(key=rank, reverse=True)
    for c in cands[:COMPARED]:
        add_comparison(ck, c, arch if c.source == "wayback" else ref, focus)
    return cands


def add_comparison(ck: Checker, c: Candidate, original: dict, focus: str):
    """Store what the two pages say and how they differ, for the plain-English explanation (pipeline/explain.py).
    Runs after every decision is made and never touches the score or the bucket."""
    page = None
    if c.source != "wayback" and c.status_label in ("OK", "REDIRECT_OK"):
        page = ck.fetch(c.url)                    # already in the checker's cache
    if original.get("ok") and page is not None:
        c.compare = compare_pages(original["title"], original["text"], page.title, page.text, focus)
    elif original.get("ok"):                      # an archived copy IS the original; a blocked page cannot be read
        c.compare = {"old": page_facts(original["title"], original["text"])}
    elif page is not None:
        c.compare = {"new": page_facts(page.title, page.text)}
    if original.get("ok"):
        c.compare["saved"] = fmt_ts(original["timestamp"])
        c.compare["origin"] = original.get("origin", "wayback")


def decide(cands: list[Candidate]) -> str:
    if not cands:
        return "MANUAL"
    return cands[0].bucket
