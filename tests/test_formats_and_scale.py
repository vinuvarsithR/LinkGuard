"""Tests for the newer parts: more file types, safe write-back, the scan memory (LinkDB), the command line
and the security rules. No network and no trained models needed.   Run:  python -m pytest -q"""
import json
import sys
import time
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.extract import extract_file, crawl, list_files
from pipeline.writeback import fixer_for, fix_text
from pipeline.linkdb import LinkDB
from pipeline.check import Checker, classify

OLD = "https://old.example.org/guide/intro.html"
NEW = "https://docs.example.org/guide/introduction"
OTHER = "https://old.example.org/guide/intro.html/extra"


# ---------------------------------------------------------------- sample files

def make_pptx(path: Path):
    slide = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
 xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree>
<p:sp><p:nvSpPr><p:cNvPr id="2" name="Text 1"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:txBody><a:bodyPr/>
<a:p><a:r><a:t>Read the </a:t></a:r><a:r><a:rPr><a:hlinkClick r:id="rId2"/></a:rPr><a:t>setup guide</a:t></a:r>
<a:r><a:t> before the lab. Also see https://plain.example.org/notes</a:t></a:r></a:p>
</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"""
    rels = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="{OLD}" TargetMode="External"/>
</Relationships>"""
    core = """<?xml version="1.0" encoding="UTF-8"?><cp:coreProperties
 xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
 xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/">
<dc:title>Lab deck</dc:title><dcterms:created>2021-03-04T10:00:00Z</dcterms:created></cp:coreProperties>"""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ppt/slides/slide1.xml", slide)
        z.writestr("ppt/slides/_rels/slide1.xml.rels", rels)
        z.writestr("docProps/core.xml", core)


def make_xlsx(path: Path):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Links"
    ws["A1"] = "Setup guide"
    ws["A1"].hyperlink = OLD
    ws["A2"] = f'=HYPERLINK("{OLD}","guide again")'
    ws["A3"] = "see https://plain.example.org/notes for more"
    wb.save(path)


def make_html(path: Path):
    path.write_text(f"""<html><head><title>Team wiki</title></head><body>
<p>Start with the <a href="{OLD}">setup guide</a>.</p>
<p>Not this one: <a href="{OTHER}">extra</a></p></body></html>""", encoding="utf-8")


def make_md(path: Path):
    path.write_text(f"""# Onboarding

Read the [setup guide]({OLD}) first.
Raw link: {OLD}.
Longer link that must not change: {OTHER}

[ref]: {OLD}
""", encoding="utf-8")


MAKERS = {".pptx": make_pptx, ".xlsx": make_xlsx, ".html": make_html, ".md": make_md}


@pytest.mark.parametrize("suffix", list(MAKERS))
def test_extract_and_fix_each_format(tmp_path, suffix):
    src = tmp_path / f"doc{suffix}"
    MAKERS[suffix](src)
    doc = extract_file(src)
    assert doc.status == "ok", doc.status
    urls = [o.url for o in doc.links]
    assert OLD in urls
    hit = next(o for o in doc.links if o.url == OLD)
    assert hit.clickable
    if suffix in (".pptx", ".html", ".md"):
        assert "setup guide" in hit.anchor_text

    dst = tmp_path / f"doc.fixed{suffix}"
    counts = fixer_for(suffix)(src, dst, {OLD: NEW})
    assert counts[OLD] >= 1
    after = [o.url for o in extract_file(dst).links]
    assert NEW in after and OLD not in after
    if suffix in (".html", ".md"):
        assert OTHER in after          # a longer address that starts the same way is left alone


def test_pptx_meta_and_plain_text(tmp_path):
    f = tmp_path / "deck.pptx"
    make_pptx(f)
    doc = extract_file(f)
    assert doc.title == "Lab deck" and doc.doc_date == "20210304" and doc.pages == 1
    plain = [o for o in doc.links if o.source == "plain_text"]
    assert plain and not plain[0].clickable and plain[0].location == "slide 1"


def test_xlsx_formula_link(tmp_path):
    f = tmp_path / "book.xlsx"
    make_xlsx(f)
    doc = extract_file(f)
    kinds = {o.source for o in doc.links if o.url == OLD}
    assert kinds == {"hyperlink", "formula"}
    assert any(o.location == "sheet Links cell A2" for o in doc.links)


def test_fix_text_boundaries(tmp_path):
    src, dst = tmp_path / "a.txt", tmp_path / "b.txt"
    src.write_text(f"go to {OLD}, or ({OLD}) or {OLD}/extra or {OLD}#top\n", encoding="utf-8")
    fix_text(src, dst, {OLD: NEW})
    out = dst.read_text(encoding="utf-8")
    assert out.count(NEW) == 2 and f"{OLD}/extra" in out and f"{OLD}#top" in out


def test_corrupt_file_does_not_stop_scan(tmp_path):
    (tmp_path / "bad.pptx").write_bytes(b"not a zip")
    (tmp_path / "bad.xlsx").write_bytes(b"not a zip")
    make_md(tmp_path / "good.md")
    docs = {Path(d.path).name: d for d in crawl(tmp_path)}
    assert docs["bad.pptx"].status == "corrupt" and docs["bad.xlsx"].status == "corrupt"
    assert docs["good.md"].status == "ok" and docs["good.md"].links


# ---------------------------------------------------------------- scan memory

def test_unchanged_files_are_not_reopened(tmp_path, monkeypatch):
    make_md(tmp_path / "a.md")
    db = LinkDB(tmp_path / "db" / "lg.db")
    first = list(crawl(tmp_path, cache=db))
    import pipeline.extract as ex
    monkeypatch.setattr(ex, "extract_file", lambda p: (_ for _ in ()).throw(AssertionError("re-opened")))
    second = list(crawl(tmp_path, cache=db))
    assert [len(d.links) for d in first] == [len(d.links) for d in second]
    assert second[0].links[0].url == first[0].links[0].url


def test_check_cache_and_history(tmp_path):
    db = LinkDB(tmp_path / "lg.db", max_age_hours=1)
    db.put_check("k1", {"key": "k1", "label": "HARD_BROKEN", "group": "broken"})
    db.put_check("k2", {"key": "k2", "label": "TIMEOUT", "group": "broken"})
    assert db.get_check("k1")["label"] == "HARD_BROKEN"
    assert db.get_check("k2") is None                     # temporary failures are always re-checked
    assert LinkDB(tmp_path / "lg.db", max_age_hours=0).get_check("k1") is None

    db.record("run1", {"k1": {"label": "OK", "group": "ok"}})
    time.sleep(0.01)
    db.record("run2", {"k1": {"label": "HARD_BROKEN", "group": "broken"}})
    time.sleep(0.01)
    db.record("run3", {"k1": {"label": "HARD_BROKEN", "group": "broken"}})
    assert db.previous_group("k1", "run2") in ("ok", "broken")
    since = db.broken_since("k1")
    assert since is not None
    assert db.stats()["scans"] == 3


# ---------------------------------------------------------------- whole run, offline (local links only)

def test_cli_scan_and_apply_offline(tmp_path):
    from pipeline import cli
    repo = tmp_path / "repo"
    (repo / "handouts").mkdir(parents=True)
    (repo / "archive").mkdir()
    (repo / "archive" / "syllabus-2021.pdf").write_bytes(b"%PDF-1.4 placeholder")
    (repo / "handouts" / "week1.md").write_text(
        "# Week 1\n\nThe [syllabus](old/syllabus-2021.pdf) explains grading.\n", encoding="utf-8")
    (repo / "handouts" / "week2.md").write_text(
        "# Week 2\n\nAgain, see the [syllabus](old/syllabus-2021.pdf).\n", encoding="utf-8")
    out, db = tmp_path / "runs", tmp_path / "db" / "lg.db"
    rc = cli.main(["--db", str(db), "scan", str(repo), "--out", str(out), "--private", "--no-models",
                   "--quiet", "--extract-workers", "1", "--fail-on", "broken"])
    assert rc == 2                                       # a broken link was found
    run_dir = next(out.iterdir())
    st = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    assert st["summary"]["groups"] == {"broken": 1}
    rem = st["remedies"]["file:handouts/old/syllabus-2021.pdf"]
    assert rem["decision"] == "AUTO" and rem["candidates"][0]["url"] == "archive/syllabus-2021.pdf"
    assert st["summary"]["occurrences_to_fix"] == 2

    assert cli.main(["--db", str(db), "apply", str(run_dir), "--auto-only"]) == 0
    fixed = (run_dir / "fixed" / "handouts" / "week1.fixed.md").read_text(encoding="utf-8")
    assert "(../archive/syllabus-2021.pdf)" in fixed     # relative to the document, not the scanned folder
    assert (run_dir / "fixed" / "handouts" / "week2.fixed.md").exists()
    assert (repo / "handouts" / "week1.md").read_text(encoding="utf-8").count("old/syllabus") == 1  # original kept


def test_review_sheet_round_trip(tmp_path):
    """Reviewer approves in Excel with an override address; apply uses it."""
    import openpyxl
    from pipeline import cli
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "notes.md").write_text("See [the form](forms/leave.docx).\n", encoding="utf-8")
    out, db = tmp_path / "runs", tmp_path / "lg.db"
    cli.main(["--db", str(db), "scan", str(repo), "--out", str(out), "--private", "--no-models", "--quiet",
              "--extract-workers", "1"])
    run_dir = next(out.iterdir())
    xlsx = run_dir / "link_report.xlsx"
    wb = openpyxl.load_workbook(xlsx)
    ws = wb["Review"]
    hdr = [c.value for c in ws[1]]
    ws.cell(2, hdr.index("Approve (Y/N)") + 1, "Y")
    ws.cell(2, hdr.index("Override URL") + 1, "https://intranet.example.com/forms/leave")
    ws.cell(2, hdr.index("Reviewer") + 1, "Asha")
    wb.save(xlsx)
    assert cli.main(["--db", str(db), "apply", str(run_dir)]) == 0
    assert "(https://intranet.example.com/forms/leave)" in (run_dir / "fixed" / "notes.fixed.md").read_text()
    log = (run_dir / "change_log.csv").read_text(encoding="utf-8")
    assert "Asha" in log and "applied" in log


# ---------------------------------------------------------------- security

def test_cloud_metadata_never_fetched():
    ck = Checker(private=True, retries=0)
    r = classify(ck, "k", "http://169.254.169.254/latest/meta-data/", "web")
    assert r.label == "BLOCKED" and "metadata" in r.rule


def test_api_key_required(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server
    monkeypatch.setitem(server.SETTINGS, "api_key", "s3cret")
    c = TestClient(server.app)
    assert c.get("/api/runs").status_code == 401
    assert c.get("/api/runs", headers={"X-API-Key": "wrong"}).status_code == 401
    assert c.get("/api/runs", headers={"X-API-Key": "s3cret"}).status_code == 200
    assert c.get("/healthz").status_code == 200


def test_allowed_roots(tmp_path, monkeypatch):
    import server
    monkeypatch.setitem(server.SETTINGS, "allowed_roots", [str(tmp_path / "shared")])
    (tmp_path / "shared" / "hr").mkdir(parents=True)
    assert server.folder_allowed(tmp_path / "shared" / "hr")
    assert not server.folder_allowed(tmp_path)


# ---------------------------------------------------------------- decisions chosen from the 20 Dec 2026 results

def test_verifier_never_auto_fixes_alone():
    from pipeline.remedy import Candidate, score_with_model

    class V:
        auto_threshold, suggest_threshold = 0.95, 0.835

    weak_rules = Candidate(url="u", source="repo_search", source_name="s", title_sim=0.3, text_sim=0.3,
                           same_site=True, model_prob=0.99)
    assert score_with_model(weak_rules, V()).bucket == "MANUAL"        # model sure, rules not: no fix
    certain = Candidate(url="u", source="url_variant", source_name="s", title_sim=0.95, text_sim=0.95,
                        same_site=True, model_prob=0.9)
    assert score_with_model(certain, V()).bucket == "AUTO"             # both agree
    doubted = Candidate(url="u", source="url_variant", source_name="s", title_sim=0.95, text_sim=0.95,
                        same_site=True, model_prob=0.5)
    assert score_with_model(doubted, V()).bucket == "MANUAL"           # rules sure, model not: no fix


def test_bm25_left_out_when_e5_is_loaded():
    import numpy as np
    from pipeline.index import RepoIndex

    class FakeE5:
        settings = {}
        folder = "fake"

        def encode_passages(self, texts):
            return np.eye(len(texts), dtype="float32")

        def encode_queries(self, texts):
            return np.array([[0, 0, 1]], dtype="float32")     # E5 says page 3

    pages = [("u1", "grading policy", "grading policy " * 20), ("u2", "x", "other words " * 20),
             ("u3", "y", "more text " * 20)]
    idx = RepoIndex(pages, retriever=FakeE5())
    hit = idx.search("grading policy", k=1, mode="hybrid")[0]
    assert hit["url"] == "u3" and "bm25" not in hit["ranks"]          # BM25 (which says u1) has weight 0
    assert RepoIndex(pages).search("grading policy", k=1, mode="hybrid")[0]["url"] == "u1"  # no E5: BM25


# ---------------------------------------------------------------- sitemap and Wayback-redirect candidates

def _mock_checker(routes):
    import httpx
    from pipeline.check import Checker

    def handler(req):
        key = str(req.url).split("?")[0]
        if key in routes:
            st, body, headers = routes[key]
            return httpx.Response(st, content=body.encode() if isinstance(body, str) else body, headers=headers)
        return httpx.Response(404, content=b"not found")
    ck = Checker(retries=0, wayback_base="https://archive.example", wayback_web="https://wb.example")
    ck.client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    return ck


def test_sitemap_finds_renamed_folder():
    from pipeline import discover
    discover._sitemaps.clear()
    ck = _mock_checker({
        "https://shop.example/robots.txt": (200, "User-agent: *\nSitemap: https://shop.example/sm-index.xml\n", {}),
        "https://shop.example/sm-index.xml": (200, "<sitemapindex><sitemap><loc>https://shop.example/sm-blog.xml</loc>"
                                              "</sitemap><sitemap><loc>https://shop.example/sm-products.xml</loc>"
                                              "</sitemap></sitemapindex>", {}),
        "https://shop.example/sm-products.xml": (200, "<urlset><url><loc>https://shop.example/products/the-river-book"
                                                 "</loc></url><url><loc>https://shop.example/products/other</loc>"
                                                 "</url></urlset>", {}),
        "https://shop.example/sm-blog.xml": (200, "<urlset><url><loc>https://shop.example/blog/river</loc></url>"
                                             "</urlset>", {}),
    })
    assert discover.sitemap_candidates(ck, "https://shop.example/product/the-river-book") == \
        ["https://shop.example/products/the-river-book"]
    assert discover.sitemap_candidates(ck, "https://shop.example/product/zz") == []      # too short to match


def test_archived_redirect_target():
    from pipeline import discover
    ck = _mock_checker({
        "https://wb.example/cdx/search/cdx": (200, '[["timestamp","original","statuscode"],'
                                              '["20230101000000","http://old.example/guide/","301"]]', {}),
        "https://wb.example/web/20230101000000id_/http://old.example/guide/":
            (301, "", {"location": "https://wb.example/web/20230101000000id_/https://new.example/guide/"}),
    })
    assert discover.archived_redirects(ck, "http://old.example/guide/") == ["https://new.example/guide/"]
    ck.private = True
    assert discover.archived_redirects(ck, "http://old.example/guide/") == []             # never in private mode


def test_blocked_strong_lead_is_unverified_suggestion(monkeypatch):
    """A page found by the old address's own redirect, on a site that blocks bots: offered, but never AUTO."""
    from pipeline import remedy, discover
    from pipeline.check import Checker, CheckResult
    ck = Checker(private=True, retries=0)
    monkeypatch.setattr(ck, "reference", lambda url, ts="": {"ok": True, "title": "Safety at sports grounds",
                                                              "text": "guidance " * 50, "timestamp": "20111202",
                                                              "origin": "wayback", "url": "x"})
    monkeypatch.setattr(discover, "archived_redirects", lambda ck, url, k=2: ["http://new.example/"])
    monkeypatch.setattr(discover, "sitemap_candidates", lambda ck, url, k=4: [])
    monkeypatch.setattr(remedy, "url_variants", lambda url: [])
    blocked = CheckResult(key="k", url="http://new.example/", label="BLOCKED", name="Blocked", group="unknown",
                          rule="403", confidence="medium")
    monkeypatch.setattr(remedy, "classify", lambda *a, **k: blocked)
    res = CheckResult(key="k", url="http://old.example/", label="TIMEOUT", name="Timed out", group="broken",
                      rule="", confidence="medium")
    cands = remedy.remediate(ck, res, "", Path("."))
    live = [c for c in cands if c.source == "archived_redirect"]
    assert live and live[0].unverified and live[0].bucket == "SUGGEST"
    assert any("Unverified" in r for r in live[0].reasons)
