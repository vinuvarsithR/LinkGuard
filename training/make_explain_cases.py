"""Test cases for the plain-English explanations: real pages that moved, changed or disappeared.

Each case is one broken link with the suggestion LinkGuard's own code makes for it. The pages are real, each site at two
moments: 14 public manuals as shipped in Ubuntu 18.04 (2018) and Ubuntu 24.04 (2024), and one company's own policies,
the public GitLab staff handbook of February 2024 and of 22 December 2026. The older page plays the saved copy of the
original, the newer site plays the live site, and the link's text and sentence come from a real link on the older site.
Because it is known which newer page is the same document, every suggestion is known to be right or wrong.

What is simulated is only the event (served in memory, nothing on the internet is contacted while building):
    moved      the old address gives 404, the page lives at a new address
    redirect   the old address permanently redirects to the new one
    home       the old address sends everyone to the front page
    removed    the page does not exist any more, so whatever is suggested is the WRONG page
    archive    the whole site is gone and only an archived copy is left

    python training/make_explain_cases.py --work data/explain --out data/explain/cases.jsonl

Linux only (uses dpkg-deb); also needs `pip install markdown`. The pages keep their own licences, so page text is never
committed to this repository.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import io
import json
import random
import re
import subprocess
import tarfile
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from common import ROOT, log
from pipeline.check import Checker, classify, html_title_text
from pipeline.compare import content_words, sentences
from pipeline.extract import make_occ, Document, squash
from pipeline.index import RepoIndex
from pipeline.remedy import remediate
from pipeline.snapshots import SnapshotStore

ARCHIVE = "http://archive.ubuntu.com/ubuntu/"
OLD, NEW = "bionic", "noble"
D = "usr/share/doc/"
# name: (split, old package, new package, folder of the English pages in each)
MANUALS = {
    "django": ("dev", "python-django-doc", "python-django-doc", D + "python-django-doc/html", D + "python-django-doc/html"),
    "postgresql": ("dev", "postgresql-doc-10", "postgresql-doc-16", D + "postgresql-doc-10/html", D + "postgresql-doc-16/html"),
    "debian-faq": ("dev", "debian-faq", "debian-faq", D + "debian/FAQ", D + "debian/FAQ"),
    "flask": ("dev", "python-flask-doc", "python-flask-doc", D + "python-flask-doc/html", D + "python-flask-doc/html"),
    "debian-policy": ("test", "debian-policy", "debian-policy", D + "debian-policy", D + "debian-policy"),
    "developers-reference": ("test", "developers-reference", "developers-reference", D + "developers-reference",
                             "usr/share/developers-reference"),
    "debian-reference": ("test", "debian-reference-en", "debian-reference-en", "usr/share/debian-reference",
                         D + "debian-reference-common/docs"),
    "securing-debian": ("test", "harden-doc", "harden-doc", D + "harden-doc/html/securing-debian-howto",
                        D + "harden-doc/html/en-US"),
    "krb5": ("test", "krb5-doc", "krb5-doc", D + "krb5-doc", D + "krb5-doc"),
    "apache": ("test", "apache2-doc", "apache2-doc", D + "apache2-doc/manual/en", D + "apache2-doc/manual/en"),
    "borgbackup": ("test", "borgbackup-doc", "borgbackup-doc", D + "borgbackup/html", D + "borgbackup/html"),
    "keystone": ("test", "keystone-doc", "keystone-doc", D + "keystone-doc/html", D + "keystone/html"),
    "git": ("test", "git-doc", "git-doc", D + "git-doc", D + "git-doc"),
    "python": ("test", "python3.7-doc", "python3.12-doc", D + "python3.7/html", D + "python3.12/html"),
}
# one company's policies: the pages of GitLab's public handbook at two commits (split "company", never used for tuning)
HANDBOOK = "https://gitlab.com/api/v4/projects/42817607/repository/archive.tar.gz?sha={}&path=content/handbook"
HANDBOOK_OLD, HANDBOOK_NEW = "7ae9ec2fd6d01afde782190520635d96165e7906", "8716704a28b529a2509e4548277ee915866952bf"
POLICIES = re.compile(r"(?:people-policies|people-group|total-rewards|finance|legal|hiring|travel|tax|leadership|entity|"
                      r"company|communication|it|internal-audit|labor-and-employment-notices)/.*|[^/]+")
SAVED = {"handbook": "20240229000000"}        # when the older copy of a site was made
SAVED_MANUALS = "20180426000000"
# renamed pages whose title changed too, checked by hand
SAME_PAGE = {("developers-reference", "ch02.html"): "new-maintainer.html",
             ("developers-reference", "ch04.html"): "resources.html",
             ("debian-faq", "ch-ftparchives.html"): "ftparchives.html"}
SKIP = re.compile(r"(^|/)(index|genindex|search|py-modindex|modindex|contents|footnotes|bookindex|glossary|_sources|"
                  r"_modules|genindex-.*|README|download|license|copyright|LICENSE|mitK5license)[^/]*\.html$|/refs/|"
                  r"\.(?:de|fr|ja|it|es|nl|ru|pt|zh-cn|zh-tw|pt-br|tr|ko|da|id)\.html$|(^|/)release-\d")
PLAN = ["moved", "removed", "moved", "removed", "redirect", "moved", "removed", "home", "moved", "removed", "archive",
        "moved"]
FRONT = "<html><head><title>{n} documentation</title></head><body><h1>{n} documentation</h1><p>Welcome to the {n} " \
        "documentation. Use the menu to find the page that you need.</p></body></html>"


# ---------------------------------------------------------------- the manuals

def packages(release: str, work: Path) -> dict[str, dict]:
    out = {}
    for comp in ("main", "universe"):
        f = work / f"Packages-{release}-{comp}.gz"
        if not f.exists():
            r = httpx.get(f"{ARCHIVE}dists/{release}/{comp}/binary-amd64/Packages.gz", timeout=300)
            r.raise_for_status()
            f.write_bytes(r.content)
        for block in gzip.open(f, "rt", errors="replace").read().split("\n\n"):
            d = dict(re.findall(r"(?m)^(Package|Version|Filename|SHA256): (.*)$", block))
            if d.get("Package"):
                out[d["Package"]] = d
    return out


def unpack(pkg: dict, folder: Path) -> Path:
    """Download one .deb (checked against the archive's SHA-256) and unpack it."""
    if not folder.exists():
        r = httpx.get(ARCHIVE + pkg["Filename"], timeout=300, follow_redirects=True)
        r.raise_for_status()
        if hashlib.sha256(r.content).hexdigest() != pkg["SHA256"]:
            raise SystemExit(f"checksum mismatch: {pkg['Filename']}")
        deb = folder.with_suffix(".deb")
        deb.parent.mkdir(parents=True, exist_ok=True)
        deb.write_bytes(r.content)
        folder.mkdir(parents=True)
        subprocess.run(["dpkg-deb", "-x", str(deb), str(folder)], check=True)
    return folder


def handbook_page(md: str) -> str:
    """Markdown with a title block on top -> a plain web page whose links lead to the other pages of the same copy."""
    import markdown
    m = re.match(r"---\s*\n(.*?)\n---\s*\n", md, re.S)
    head, body = (m.group(1), md[m.end():]) if m else ("", md)
    t = re.search(r"(?m)^title:\s*(.+?)\s*$", head)
    title = html.escape(t.group(1).strip("\"'")) if t else ""
    body = markdown.markdown(re.sub(r"\{\{[<%].*?[%>]\}\}", " ", body, flags=re.S),      # without Hugo's own tags
                             extensions=["tables", "fenced_code", "sane_lists"])
    body = re.sub(r'href="(?:https://(?:about|handbook)\.gitlab\.com)?/handbook/([^"#?]+?)/?(?:[#?][^"]*)?"',
                  r'href="/\1.html"', body)
    return f"<html><head><title>{title} | The GitLab Handbook</title></head><body><h1>{title}</h1>{body}</body></html>"


def handbook(commit: str, folder: Path) -> Path:
    if not folder.exists():
        r = httpx.get(HANDBOOK.format(commit), timeout=600, follow_redirects=True)
        r.raise_for_status()
        part = folder.with_name(folder.name + ".part")
        with tarfile.open(fileobj=io.BytesIO(r.content)) as tar:
            for m in tar:
                key = re.sub(r"(^|/)_?index$", "", m.name.split("/content/handbook/", 1)[-1][:-3])
                if m.isfile() and m.name.endswith(".md") and key and ".." not in key:
                    out = part / f"{key}.html"
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(handbook_page(tar.extractfile(m).read().decode("utf-8", "replace")), encoding="utf-8")
        part.rename(folder)
    return folder


def read_html(p: Path) -> str:
    return p.read_bytes().decode("utf-8", "replace")


def load_pages(root: Path) -> dict[str, tuple[str, str]]:
    """{path below root: (title, text)} for real content pages, read exactly as the link checker reads them."""
    out = {}
    for p in sorted(root.rglob("*.html")):
        rel = p.relative_to(root).as_posix()
        if not p.is_file() or SKIP.search(rel):
            continue
        title, text = html_title_text(read_html(p), "text/html")
        if title and len(sentences(text)) >= 4:
            out[rel.replace(".en.html", ".html")] = (title, text)
    return out


def title_core(t: str) -> str:
    """'Chapter 3. Debian Developer's Duties' and '3. Debian Developer's Duties — developers-reference 13.4 ...'"""
    t = re.sub(r"^Securing Debian Manual - |^The Debian GNU/Linux FAQ - ", "", t)
    t = re.split(r"\s+[—|]\s+|\s+&\w+;\s+", t)[0]
    return squash(re.sub(r"^(?:chapter|appendix)?\s*[A-Z]?[\d.]*\d\.?\s+|^(?:chapter|appendix) [A-Z]\.\s+", "", t, flags=re.I)).lower()


def same_document(name: str, old: dict, new: dict) -> dict[str, str]:
    """old path -> new path of the same document: same path, else the same title (when only one page has it)."""
    by_title: dict[str, list[str]] = {}
    for p, (t, _) in new.items():
        by_title.setdefault(title_core(t), []).append(p)
    out = {}
    for p, (t, _) in old.items():
        hit = SAME_PAGE.get((name, p)) or (p if p in new else None)
        if hit is None and len(by_title.get(title_core(t), [])) == 1:
            hit = by_title[title_core(t)][0]
        if hit in new:
            out[p] = hit
    return out


def link_contexts(root: Path, targets: dict) -> dict[str, dict]:
    """For each page, one real link to it from another 2018 page: link text, sentence around it, page title."""
    best: dict[str, tuple[int, dict]] = {}
    for src in sorted(root.rglob("*.html")):
        rel = src.relative_to(root).as_posix().replace(".en.html", ".html")
        if not src.is_file() or SKIP.search(src.relative_to(root).as_posix()):
            continue
        soup = BeautifulSoup(read_html(src), "html.parser")
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        for a in soup.find_all("a", href=True):
            href = urldefrag(a["href"])[0]
            if not href or "://" in href:
                continue
            t = unquote(urlsplit(urljoin("http://x/" + rel, href)).path.lstrip("/")).replace(".en.html", ".html")
            if t not in targets or t == rel:
                continue
            block = a.find_parent(["p", "dd", "li"])
            anchor, ctx = a.get_text(" ", strip=True), squash(block.get_text(" ")) if block else ""
            if not 9 <= len(ctx.split()) <= 90 or len(anchor) < 4 or anchor.lower() in ("next", "previous", "prev", "home", "up"):
                continue
            i = ctx.find(squash(anchor))          # the part of the paragraph around the link
            ctx = ctx[max(0, i - 160): i + len(anchor) + 160]
            good = len(set(content_words(ctx)) & set(content_words(" ".join(targets[t]))))
            if t not in best or good > best[t][0]:
                best[t] = (good, {"anchor": anchor, "context": ctx, "doc_title": title, "doc_name": Path(rel).name})
    return {t: c for t, (_, c) in best.items()}


# ---------------------------------------------------------------- one case through LinkGuard's own code

def fake_web(host: str, name: str, kind: str, old_url: str, new_url: str, live: dict[str, str], archived: str, saved: str):
    def handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url).split("?")[0]
        html = {"content-type": "text/html; charset=utf-8"}
        if u.startswith("https://archive.example/wayback/available"):
            hit = {"closest": {"available": True, "status": "200", "timestamp": saved,
                               "url": f"https://web.archive.example/web/{saved}/{old_url}"}} if archived else {}
            return httpx.Response(200, json={"archived_snapshots": hit})
        if u.startswith("https://web.archive.example/web/") and archived:
            return httpx.Response(200, text=archived, headers=html)
        if req.url.host != host:
            return httpx.Response(404, text="not found")
        if kind == "archive":
            raise httpx.ConnectError("[Errno -2] Name or service not known", request=req)
        if u == old_url and kind == "redirect":
            return httpx.Response(301, headers={"location": new_url})
        if u == old_url and kind == "home":
            return httpx.Response(302, headers={"location": f"https://{host}/"})
        if u == f"https://{host}/":
            return httpx.Response(200, text=FRONT.format(n=name.title()), headers=html)
        if u in live:
            return httpx.Response(200, text=live[u], headers=html)
        return httpx.Response(404, text="<html><title>404 Not Found</title><h1>Not Found</h1></html>", headers=html)
    return httpx.MockTransport(handler)


def build(name: str, split: str, old_root: Path, new_root: Path, n: int, seed: int, tmp: Path) -> list[dict]:
    rnd = random.Random(f"{seed}-{name}")
    old, new = load_pages(old_root), load_pages(new_root)
    same = same_document(name, old, new)
    ctx = link_contexts(old_root, old)
    host, saved = f"docs.{name}.example", SAVED.get(name, SAVED_MANUALS)
    url_old = lambda p: f"https://{host}/{saved[:4]}/{p}"
    url_new = lambda p: f"https://{host}/manual/{p}"
    raw_new = {url_new(p): (new_root / p if (new_root / p).exists() else new_root / p.replace(".html", ".en.html"))
               for p in new}
    live = {u: read_html(f) for u, f in raw_new.items()}
    pool = [p for p in sorted(old) if p in ctx and (name != "handbook" or POLICIES.fullmatch(p))]
    rnd.shuffle(pool)
    log(f"{name}: {len(old)} old pages, {len(new)} new, {len(same)} matched, {len(pool)} with a real link to them")
    full_index = RepoIndex([(url_new(p), t, x) for p, (t, x) in new.items()])
    cases = []
    for kind in [PLAN[i % len(PLAN)] for i in range(n)]:
        while pool:
            p = pool.pop()
            if kind == "removed" or p in same:
                break
        else:
            break
        right = url_new(same[p]) if p in same else ""
        gone = kind == "removed"
        site = {u: h for u, h in live.items() if not (gone and u == right)}
        index = full_index
        if gone and right:
            index = RepoIndex([(url_new(q), t, x) for q, (t, x) in new.items() if url_new(q) != right])
        store = SnapshotStore(tmp / f"{name}-{len(cases)}.db")
        if kind != "archive":
            store.save(url_old(p), *old[p], ts=saved)
        old_file = old_root / p if (old_root / p).exists() else old_root / p.replace(".html", ".en.html")
        ck = Checker(retries=0, snapshots=store, check_network=False, wayback_base="https://archive.example",
                     wayback_web="https://web.archive.example")
        ck.client = httpx.Client(transport=fake_web(host, name, kind, url_old(p), right, site,
                                                    read_html(old_file) if kind == "archive" else "", saved),
                                 follow_redirects=False)
        c = ctx[p]
        doc = Document(path=f"/docs/{c['doc_name']}", name=c["doc_name"], doc_type="html", title=c["doc_title"])
        occ = make_occ(doc, "link 1", url_old(p), c["anchor"], c["context"], "href", True).to_dict()
        r = classify(ck, occ["key"], occ["url"], "web", doc_date=saved[:8])
        cands = [x.to_dict() for x in remediate(ck, r, saved[:8], tmp, context=c, index=index)]
        best = cands[0] if cands else {}
        cases.append({"id": f"{name}-{len(cases):02d}", "manual": name, "split": split, "kind": kind,
                      "result": r.to_dict(), "occurrence": occ, "doc_title": c["doc_title"], "candidates": cands,
                      "truth": "" if not best else "same" if best["url"] == right or best["source"] == "wayback" else "different",
                      "right_url": "" if gone else right})
    return cases


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", default=str(ROOT / "data" / "explain"))
    ap.add_argument("--out", default="")
    ap.add_argument("--test-per-manual", type=int, default=12)
    ap.add_argument("--dev-per-manual", type=int, default=24)
    ap.add_argument("--company", type=int, default=36, help="cases from the company handbook")
    ap.add_argument("--only", default="", help="only this split (dev / test / company) or this manual")
    ap.add_argument("--seed", type=int, default=20261222)
    a = ap.parse_args()
    work = Path(a.work)
    (work / "manuals").mkdir(parents=True, exist_ok=True)
    pk_old, pk_new = packages(OLD, work), packages(NEW, work)
    import tempfile
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        if a.only in ("", "company", "handbook"):
            rows += build("handbook", "company", handbook(HANDBOOK_OLD, work / "manuals" / "handbook-old"),
                          handbook(HANDBOOK_NEW, work / "manuals" / "handbook-new"), a.company, a.seed, Path(tmp))
        for name, (split, po, pn, ro, rn) in MANUALS.items():
            if a.only and a.only not in (split, name):
                continue
            o = unpack(pk_old[po], work / "manuals" / f"{name}-old") / ro
            w = unpack(pk_new[pn], work / "manuals" / f"{name}-new") / rn
            rows += build(name, split, o, w, a.test_per_manual if split == "test" else a.dev_per_manual, a.seed, Path(tmp))
    out = Path(a.out or work / "cases.jsonl")
    with open(out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    count: dict = {}
    for r in rows:
        b = r["candidates"][0]["bucket"] if r["candidates"] else "none"
        k = (r["split"], r["kind"], r["truth"] or "no candidate", b)
        count[k] = count.get(k, 0) + 1
    for k, v in sorted(count.items()):
        log(f"  {v:3} {' / '.join(k)}")
    log(f"{len(rows)} cases -> {out}")


if __name__ == "__main__":
    main()
