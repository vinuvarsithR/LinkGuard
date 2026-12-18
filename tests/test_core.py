"""Fast tests that need no network and no trained models.  Run:  python -m pytest -q"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.snapshots import SnapshotStore, is_internal
from pipeline.index import RepoIndex, rrf, tokenize
from pipeline.textfmt import page_text, query_text
from pipeline.check import Checker


def test_internal_hosts_never_leave():
    for u in ["http://intranet/hr/policy", "https://wiki.corp/page", "http://10.1.2.3/x", "http://192.168.0.5/",
              "https://sharepoint.acme.com/sites/hr", "http://localhost:8000/"]:
        assert is_internal(u), u
    assert not is_internal("https://www.python.org/doc/")
    assert is_internal("https://docs.acme.com/a", extra_domains=("acme.com",))


def test_snapshot_store_reference(tmp_path):
    s = SnapshotStore(tmp_path / "s.db")
    body = "Grading policy for CS101. Assignments 40%, quizzes 20%, final exam 40%. " * 3
    assert s.save("http://x.org/a", "Old title", body, ts="20200101000000")
    assert not s.save("http://x.org/a", "Old title", body, ts="20200102000000")       # same version
    assert s.save("http://x.org/a", "New title", body + " updated", ts="20240101000000")
    assert s.reference("http://x.org/a")["title"] == "New title"
    assert s.reference("http://x.org/a", before="20210101")["title"] == "Old title"
    assert s.reference("http://x.org/a", before="20000101")["title"] == "Old title"      # oldest as fallback
    assert s.reference("http://x.org/missing") == {}
    assert s.count() == 1 and len(s.all_pages()) == 1


def test_private_mode_blocks_archive():
    ck = Checker(private=True)
    assert not ck.outside_allowed("https://www.python.org/")
    ck2 = Checker(private=False)
    assert ck2.outside_allowed("https://www.python.org/")
    assert not ck2.outside_allowed("http://intranet/hr")
    demo = Checker(wayback_base="http://localhost:8765", private=True)
    assert demo.outside_allowed("http://localhost:8765/x")      # demo archive runs on this machine


def test_rrf_and_bm25_search():
    assert rrf([[1, 2, 3], [3, 1]])[0][0] in (1, 3)
    pages = [("u1", "HTML tables tutorial", "rows columns table tags " * 20),
             ("u2", "CS101 Introduction to Computing", "course outline grading policy lectures " * 20),
             ("u3", "Campus news", "events sports clubs " * 20)]
    idx = RepoIndex(pages)
    hits = idx.search("CS101 course grading policy", k=2, mode="bm25")
    assert hits[0]["url"] == "u2"
    assert all(h["url"] != "u2" for h in idx.search("CS101 course", k=3, mode="bm25", exclude={"u2"}))
    assert idx.search("zzz unknownword", k=3, mode="bm25") == []


def test_text_shapes():
    assert page_text("Title", "Title - body text here").startswith("Title. body")
    q = query_text("course page", "See the course page for the grading policy.", "Handout")
    assert "course page" in q and "(from: Handout)" in q
    assert query_text("https://x.org/a", "ctx") == "ctx"
    assert tokenize("The CS101 course") == ["cs101", "course"]
