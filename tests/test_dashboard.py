"""What the web interface is told about finished scans: the counts, the history, who backed a fix, and who may browse
folders. All scans here are made up in the test.   Run:  python -m pytest -q"""
import json
import re
import sys
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import dashboard
from pipeline.dashboard import History, View, backing, libraries, make_router

ON = {"retriever": "on", "verifier": "on", "page_state": "off"}
OFF = {"retriever": "off (no trained model folder)", "verifier": "off (no trained model folder)"}


def offer(url, bucket="SUGGEST", source="sitemap", **more):
    return {"url": url, "source": source, "source_name": f"found by {source}", "bucket": bucket, "title": "Page",
            "title_sim": .9, "text_sim": .9, "model_prob": None, "search_rank": None, "veto": "", "reasons": [],
            "unverified": False, "score": 80, **more}


def scan(root, links, models=OFF, changes=()):
    """A finished scan. links: {address: (group, [(document, words, is it a real link)], [offers])}"""
    docs, places, results, remedies = {}, [], {}, {}
    for url, (group, where, offers) in links.items():
        results[url] = {"key": url, "url": url, "group": group, "label": "", "name": group}
        for i, (doc, words, real) in enumerate(where):
            docs[doc] = {"path": str(root / doc), "name": Path(doc).name, "doc_type": Path(doc).suffix[1:], "status": "ok"}
            places.append({"key": url, "raw_url": url, "doc_path": str(root / doc), "doc_name": Path(doc).name,
                           "location": f"page {i + 1}", "anchor_text": words, "clickable": real,
                           "context": f"Read the {words} first."})
        if offers:
            best = [o["bucket"] for o in offers]
            remedies[url] = {"key": url, "candidates": offers,
                             "decision": next((b for b in ("AUTO", "SUGGEST") if b in best), "MANUAL")}
    groups = {g: sum(r["group"] == g for r in results.values()) for g in dashboard.GROUPS}
    return {"folder": str(root), "documents": list(docs.values()), "occurrences": places, "results": results,
            "remedies": remedies, "summary": {"groups": groups, "models": models, "seconds": 3}, "changes": list(changes)}


def change(doc, old, new, status="applied", source="sitemap", at="2026-12-20T10:00:00", by="Asha"):
    return {"file": doc, "location": "page 1", "old_url": old, "new_url": new, "status": status, "approved_by": by,
            "time": at, "candidate_source": f"found by {source}"}


def save(runs, run_id, state):
    (runs / run_id).mkdir(parents=True, exist_ok=True)
    (runs / run_id / "results.json").write_text(json.dumps(state), encoding="utf-8")


@pytest.fixture
def disk(tmp_path):
    """A workspace with its History, and a way to open the interface's API on it."""
    class Disk:
        docs, runs, uploads, demo = tmp_path / "docs", tmp_path / "runs", tmp_path / "uploads", tmp_path / "demo"

        def __init__(self):
            for p in (self.docs, self.runs, self.uploads, self.demo):
                p.mkdir()
            self.history = History(self.runs, self.demo, self.uploads)

        def api(self, settings=None, shared=False, who=None, allowed=lambda p: True):
            from pipeline.runner import Run
            app, live = FastAPI(), {}

            def get_run(run_id):
                if not (self.runs / run_id / "results.json").exists():
                    raise HTTPException(404, "run not found")
                return live.setdefault(run_id, Run.load(self.runs / run_id))

            @app.middleware("http")
            async def login(request, call_next):
                if who is not None:
                    request.state.who = who
                return await call_next(request)
            app.include_router(make_router(self.runs, self.uploads, self.demo, settings or {}, shared, live, get_run, allowed))
            return TestClient(app)
    return Disk()


DOC = [("a.docx", "leave policy", True)]
MIXED = {
    "http://x/ok": ("ok", DOC, []),
    "http://x/moved": ("ok", DOC, [offer("http://x/here", source="redirect")]),
    "http://x/moved-weak": ("ok", DOC, [offer("http://x/other", "MANUAL")]),
    "http://x/login": ("unknown", DOC, []),
    "http://x/certain": ("broken", DOC, [offer("http://x/new", "AUTO")]),
    "http://x/maybe": ("wrong", DOC, [offer("http://x/new2")]),
    "http://x/lost": ("broken", DOC, [offer("http://x/no", "MANUAL")]),
    "http://x/lost2": ("broken", DOC, []),
}


# ---------------------------------------------------------------- counts

def test_every_problem_is_counted_once(disk):
    save(disk.runs, "20261220-100000-aaaa", scan(disk.docs, MIXED))
    d = disk.history.all()[0]
    assert d["groups"] == {"ok": 3, "broken": 3, "wrong": 1, "unknown": 1} and d["unique"] == 8
    assert (d["safe"], d["look"], d["nothing"]) == (1, 1, 2)
    assert d["problems"] == d["open"] == 4 and d["fixed"] == d["byhand"] == d["hand"] == 0
    assert d["moved"] == 1                       # still works; the weak offer for another one is not worth a decision


def test_fixed_open_and_by_hand_add_up(disk):
    links = {**MIXED, "http://x/printed": ("broken", [("b.pdf", "", False)], [offer("http://x/p")])}
    save(disk.runs, "20261220-100000-aaaa", scan(disk.docs, links, changes=[
        change("a.docx", "http://x/certain", "http://x/new"),
        change("b.pdf", "http://x/printed", "http://x/p", status="reported (plain text)")]))
    d = disk.history.all()[0]
    assert (d["problems"], d["fixed"], d["byhand"], d["open"]) == (5, 1, 1, 3)
    assert d["fixed_groups"] == {"broken": 1, "wrong": 0} and d["hand"] == 1
    assert {r["doc"]: (r["open"], r["hand"], r["fixed"]) for r in d["worst"]} == {"a.docx": (3, 0, 1), "b.pdf": (0, 1, 0)}
    assert (d["documents"], d["touched"]) == (2, 1)            # one document still waits for a decision


def test_a_link_in_many_places_is_one_fix(disk):
    url, new = "http://x/certain", "http://x/new"
    where = [("a.docx", "leave policy", True), ("hr/b.docx", "leave policy", True), ("c.pdf", "", False)]
    view = View(scan(disk.docs, {url: ("broken", where, [offer(new, "AUTO")])}, changes=[
        change("a.docx", url, new), change("hr/b.docx", url, new), change("c.pdf", url, new, status="reported (plain text)")]))
    made, hand = view.made(), view.left_by_hand()
    assert [(m["text"], m["places"], m["docs"], m["new"]) for m in made] == [("leave policy", 2, 2, new)]
    assert [(h["doc"], h["why"]) for h in hand] == [("c.pdf", "")]
    assert view.fixes()[0]["state"] == "fixed" and view.fixes()[0]["byhand"] == 1


def test_a_later_approval_replaces_the_earlier_one(disk):
    url = "http://x/maybe"
    view = View(scan(disk.docs, {url: ("wrong", DOC, [offer("http://x/first"), offer("http://x/second")])}, changes=[
        change("a.docx", url, "http://x/first", at="2026-12-20T10:00:00"),
        change("a.docx", url, "http://x/second", at="2026-12-20T11:00:00", by="Ravi")]))
    assert [(m["new"], m["by"]) for m in view.made()] == [("http://x/second", "Ravi")]
    assert view.done[url]["url"] == "http://x/second"


def test_a_place_that_could_not_be_rewritten_says_why(disk):
    url = "http://x/maybe"
    view = View(scan(disk.docs, {url: ("wrong", DOC, [offer("http://x/new")])},
                     changes=[change("a.docx", url, "http://x/new", status="failed: the file is read-only")]))
    assert view.left_by_hand()[0]["why"] == "failed: the file is read-only"
    assert view.done[url]["state"] == "byhand" and not view.made()


# ---------------------------------------------------------------- who backed a fix

def test_who_stands_behind_an_offer():
    says = lambda cand, models: {b["who"]: b["verdict"] for b in backing(cand, models)}
    assert says(offer("u", "AUTO", model_prob=.97, search_rank=2), ON) == {"rules": "yes", "match": "yes", "search": "yes"}
    assert says(offer("u", "MANUAL", model_prob=.2), ON) == {"rules": "no", "match": "no", "search": "unused"}
    # the model's score is not a chance of being right: no "100% sure", also not where the rules turned the page down
    said = lambda *a, **k: backing(offer("u", *a, **k), ON)[1]["text"]
    assert said("SUGGEST", model_prob=.9998) == "Says it is the same page, score over 99%"
    assert said("MANUAL", model_prob=.0001) == "Says it is another page, score under 1%"
    assert said("MANUAL", model_prob=.9998) == "Leans towards the same page, score over 99%, but that was not enough"
    assert says(offer("u"), OFF) == {"rules": "yes", "match": "off", "search": "off"}
    assert says(offer("u", unverified=True), OFF)["rules"] == "unsure"
    assert says(offer("u", "MANUAL", veto="It is another product"), ON)["rules"] == "no"
    assert says(offer("u", source="wayback"), ON) == {"rules": "yes", "match": "unused", "search": "unused"}
    moved = offer("u", source="library", unverified=True, reasons=["A document with this name is now at HR/b.docx"])
    assert backing(moved, OFF)[0] == {"who": "rules", "verdict": "unsure", "text": moved["reasons"][0]}


def test_the_reviewer_sees_what_the_original_was_called(disk):
    seen = offer("http://x/new", original="Leave policy 2024", reasons=["Compared with our own saved copy from 01 Dec 2026"])
    view = View(scan(disk.docs, {"http://x/gone": ("broken", DOC, [seen]), "http://x/lost": ("broken", DOC, [offer("http://x/n")])}))
    assert view.link("http://x/gone")["original"] == {"title": "Leave policy 2024", "url": "", "date": "2026-12-01", "own": True}
    assert view.link("http://x/lost")["original"] == {}           # there was no saved copy to compare with


def test_the_home_page_counts_who_agreed_with_the_fixes(disk):
    links, changes = {}, []
    offers = {"rules and models": offer("http://n/1", model_prob=.98, search_rank=1),
              "nothing to compare": offer("http://n/2", unverified=True), "typed": offer("http://n/3")}
    for i, (name, o) in enumerate(offers.items()):
        links[f"http://x/{i}"] = ("broken", DOC, [o])
        changes.append(change("a.docx", f"http://x/{i}", "http://typed/by-hand" if name == "typed" else o["url"]))
    save(disk.runs, "20261220-100000-aaaa", scan(disk.docs, links, ON, changes))
    assert disk.history.all()[0]["backed"] == {"rules": 1, "match": 1, "search": 1, "keywords": 0, "person": 2}
    # without the trained search model a hit in the search came from the words alone, and must not count for the model
    save(disk.runs, "20261220-100000-aaaa", scan(disk.docs, links, OFF, changes))
    assert disk.history.all()[0]["backed"]["search"] == 0 and disk.history.all()[0]["backed"]["keywords"] == 1


# ---------------------------------------------------------------- history

def test_what_changed_since_the_scan_before(disk):
    was = {"http://x/1": ("ok", DOC, []), "http://x/2": ("broken", DOC, []), "http://x/3": ("wrong", DOC, []),
           "http://x/4": ("broken", DOC, [])}
    now = {"http://x/1": ("broken", DOC, []), "http://x/2": ("ok", DOC, []), "http://x/4": ("broken", DOC, []),
           "http://x/5": ("wrong", DOC, [])}
    save(disk.runs, "20261213-080000-aaaa", scan(disk.docs, was))
    save(disk.runs, "20261214-080000-bbbb", scan(disk.docs / "another folder", now))
    save(disk.runs, "20261220-080000-cccc", scan(disk.docs, now))
    last, other, first = disk.history.all()
    assert first["since"] is None and other["since"] is None             # nothing earlier for the same folder
    s = last["since"]
    assert (s["id"], s["new"], s["added"], s["back"], s["gone"]) == ("20261213-080000-aaaa", 2, 1, 1, 1)
    assert [r["key"] for r in s["links"]] == ["http://x/1", "http://x/5"]  # what used to work comes first
    libs = libraries(disk.history.all())
    assert [(lib["name"], lib["runs"]) for lib in libs] == [("docs", 2), ("another folder", 1)]


def test_more_newly_broken_links_than_the_summary_keeps(disk):
    many = {f"http://x/{i}": ("ok", DOC, []) for i in range(70)}
    save(disk.runs, "20261213-080000-aaaa", scan(disk.docs, many))
    save(disk.runs, "20261220-080000-bbbb", scan(disk.docs, {k: ("broken", DOC, []) for k in many}))
    since = disk.history.all()[0]["since"]
    assert since["new"] == 70 and len(since["links"]) == dashboard.NEW_LINKS_KEPT
    r = disk.api().get("/api/scan/20261220-080000-bbbb/links?show=new&limit=1000").json()
    assert r["counts"]["new"] == r["total"] == len(r["rows"]) == 70


@pytest.mark.parametrize("many", [3, 70])
def test_a_fixed_link_leaves_the_list_of_new_problems(disk, many):
    """...on the home page. The scan itself goes on saying that it broke, and that it is fixed. (Above 50 links the
    comparison is made again, below that it is brought up to date.)"""
    links = {f"http://x/{i}": ("ok", DOC, []) for i in range(many)}
    broken = {k: ("broken", DOC, [offer(k + "/new")]) for k in links}
    save(disk.runs, "20261213-080000-aaaa", scan(disk.docs, links))
    save(disk.runs, "20261220-080000-bbbb", scan(disk.docs, broken))
    first = disk.api().get("/api/overview").json()["new"][0]["key"]
    assert disk.history.all()[0]["since"]["open"] == many
    save(disk.runs, "20261220-080000-bbbb", scan(disk.docs, broken, changes=[change("a.docx", first, first + "/new")]))
    since, home = disk.history.all()[0]["since"], disk.api().get("/api/overview").json()
    assert (since["new"], since["open"]) == (many, many - 1)
    assert first not in [r["key"] for r in home["new"]] and len(home["new"]) == min(many - 1, dashboard.NEW_LINKS_KEPT)
    assert {r["key"]: r["state"] for r in since["links"]}.get(first, "fixed") == "fixed"


def test_the_summary_follows_the_scan(disk):
    run = "20261220-080000-aaaa"
    save(disk.runs, run, scan(disk.docs, MIXED))
    assert disk.history.all()[0]["open"] == 4 and (disk.runs / run / "digest.json").exists()
    save(disk.runs, run, scan(disk.docs, MIXED, changes=[change("a.docx", "http://x/certain", "http://x/new")]))
    assert disk.history.all()[0]["open"] == 3
    assert History(disk.runs, disk.demo, disk.uploads).all()[0]["open"] == 3         # from the saved summary
    (disk.runs / "20261221-080000-bbbb").mkdir()
    (disk.runs / "20261221-080000-bbbb" / "results.json").write_text('{"results": ', encoding="utf-8")
    assert [d["id"] for d in disk.history.all()] == [run]                              # a damaged scan is left out


def test_samples_and_dropped_files_are_not_folders_to_look_after(disk):
    (disk.uploads / "1").mkdir()
    save(disk.runs, "20261220-080000-aaaa", scan(disk.demo, MIXED))
    save(disk.runs, "20261220-090000-bbbb", scan(disk.uploads / "1", MIXED))
    assert [lib["name"] for lib in libraries(disk.history.all())] == ["Sample documents"]
    save(disk.runs, "20261220-100000-cccc", scan(disk.docs, MIXED))
    assert [lib["name"] for lib in libraries(disk.history.all())] == ["docs"]


# ---------------------------------------------------------------- the sentence around a link

def test_the_sentence_stops_before_the_next_link(disk):
    state = scan(disk.docs, {"http://x/a": ("broken", [("a.docx", "leave policy", True)], [])})
    state["occurrences"][0]["context"] = "Old: http://x/z Read the leave policy first. Then see http://x/next for forms."
    q = View(state).quote("http://x/a")
    assert (q["before"], q["match"], q["after"]) == ("Read the ", "leave policy", " first.")


# ---------------------------------------------------------------- connected libraries and unreadable documents

def test_a_connected_library_is_shown_by_its_own_paths(disk):
    """The local copy of a library has other file names. Fixes must still be matched to their links and documents."""
    url, new = "http://x/certain", "http://x/new"
    where = [("item1/Leave policy.docx", "leave policy", True), ("item2/Budget.html", "leave policy", True)]
    state = scan(disk.docs, {url: ("broken", where, [offer(new, "AUTO")])}, changes=[
        change("item1/Leave policy.docx", url, new), change("item2/Budget.html", url, new)])
    state["source"] = {"type": "sharepoint", "name": "HR site", "connection_id": 2}
    for doc, more in zip(state["documents"], ({"remote_path": "HR/Leave: policy.docx", "web_url": "https://s/1"},
                                              {"remote_path": "HR/Budget", "web_url": "https://s/2", "native": "spreadsheet"})):
        doc.update(more)
    view = View(state)
    assert [(m["doc"], m["docs"]) for m in view.made()] == [("HR/Leave: policy.docx", 1)]
    assert [(h["doc"], h["why"], h["web_url"]) for h in view.left_by_hand()] == [("HR/Budget", "in a Google Sheet", "https://s/2")]
    assert {r["doc"]: (r["fixed"], r["hand"]) for r in view.doc_rows()} == {"HR/Leave: policy.docx": (1, 0), "HR/Budget": (0, 1)}
    source = dashboard.describe_source(state, disk.demo, disk.uploads)
    assert (source["type"], source["name"], source["path"]) == ("sharepoint", "HR site", "")


def test_documents_that_were_not_read_are_listed(disk):
    run = "20261220-080000-aaaa"
    state = scan(disk.docs, MIXED)
    state["documents"] += [{"path": str(disk.docs / "old.doc.pdf"), "name": "old.doc.pdf", "status": "encrypted"},
                           {"path": str(disk.docs / "film.pptx"), "name": "film.pptx", "status": "skipped",
                            "why": "it is larger than 100 MB"}]
    save(disk.runs, run, state)
    api = disk.api()
    d = api.get(f"/api/scan/{run}").json()
    assert d["unread"] == 2 and {(r["doc"], r["error"], r["why"]) for r in d["unread_docs"]} == {
        ("old.doc.pdf", "encrypted", ""), ("film.pptx", "skipped", "it is larger than 100 MB")}
    r = api.get(f"/api/scan/{run}/documents?show=unread").json()
    assert r["counts"] == {"all": 3, "fix": 1, "unread": 2} and r["total"] == 2
    assert [x["doc"] for x in api.get(f"/api/scan/{run}/documents?show=fix").json()["rows"]] == ["a.docx"]


# ---------------------------------------------------------------- the API

def test_pages_of_one_scan(disk):
    run = "20261220-080000-aaaa"
    save(disk.runs, run, scan(disk.docs, MIXED, changes=[change("a.docx", "http://x/certain", "http://x/new")]))
    copy = disk.runs / run / "fixed" / "hr"
    copy.mkdir(parents=True)
    (copy / "a.fixed.docx").write_bytes(b"corrected")
    api = disk.api()
    get = lambda path: api.get(f"/api/scan/{run}{path}").json()
    assert get("")["copies"] == 1 and get("")["running"] is False
    assert [r["key"] for r in get("/links?show=wrong")["rows"]] == ["http://x/maybe"]
    assert get("/links?q=LEAVE")["counts"]["all"] == 8 and get("/links?q=certain")["counts"]["all"] == 1
    assert get("/links?limit=3&offset=6")["total"] == 8 and len(get("/links?limit=3&offset=6")["rows"]) == 2
    assert get("/link?link=http%3A%2F%2Fx%2Fmaybe")["candidates"][0]["backing"][0]["who"] == "rules"
    assert get("/changes")["made"]["total"] == 1
    assert zipfile.ZipFile(BytesIO(api.get(f"/api/scan/{run}/copies.zip").content)).namelist() == ["hr/a.fixed.docx"]
    assert api.get(f"/api/scan/{run}/link?link=http%3A%2F%2Fnot%2Fhere").status_code == 404
    assert api.get("/api/scan/20200101-000000-none").status_code == 404
    home = api.get("/api/overview").json()
    assert home["fixes_total"] == 1 and home["libraries"][0]["latest"]["id"] == run
    assert api.get("/api/history").json()["rows"][0]["id"] == run


class Person:
    def __init__(self, *rights):
        self.may = lambda right: right in rights


def test_who_may_browse_folders(disk):
    (disk.docs / "HR").mkdir()
    (disk.docs / "guide.md").write_text("x")
    roots = {"allowed_roots": [str(disk.docs)]}
    inside = lambda p: disk.docs in (p, *p.parents)
    ask = lambda path="", **kw: disk.api(**kw).get("/api/folders", params={"path": str(path)})
    r = ask(disk.docs).json()                                                       # a laptop: everything
    assert [f["name"] for f in r["folders"]] == ["HR"] and r["documents"] == 1
    assert ask(shared=True).status_code == 403                                      # a server without a list of folders
    r = ask(settings=roots, shared=True, allowed=inside).json()                     # a server with one
    assert [f["path"] for f in r["folders"]] == [str(disk.docs)]
    assert ask(disk.docs, settings=roots, shared=True, allowed=inside).json()["parent"] == ""
    assert ask(disk.runs, settings=roots, shared=True, allowed=inside).status_code == 403
    viewer, reviewer, admin = Person(), Person("scan"), Person("scan", "manage")    # and with logins
    assert ask(settings=roots, shared=True, allowed=inside, who=viewer).status_code == 403
    assert ask(settings=roots, shared=True, allowed=inside, who=reviewer).status_code == 200
    assert ask(shared=True, who=reviewer).status_code == 403
    assert ask(disk.docs, shared=True, who=admin).status_code == 200


# ---------------------------------------------------------------- the files of the interface

def test_the_interface_needs_no_internet_and_misses_no_file():
    """Fonts, scripts and styles all come from this folder, so it looks the same on a network without internet."""
    static, seen = ROOT / "static", 0
    pattern = {".js": r"""(?m)^(?:import|export)\b[^;'"]*?\bfrom\s*['"]([^'"]+)['"]""", ".css": r"""url\(\s*['"]?([^'")]+)""",
               ".html": r"""(?:src|href)=["']([^"']+)"""}
    for f in static.rglob("*"):
        if f.suffix not in pattern or f.parent.name == "vendor":
            continue
        for ref in re.findall(pattern[f.suffix], f.read_text(encoding="utf-8")):
            if ref.startswith("data:"):
                continue
            assert not re.match(r"(https?:)?//", ref), f"{f.name} loads {ref} from the internet"
            target = static / ref.lstrip("/") if ref.startswith("/") else f.parent / ref
            assert target.exists(), f"{f.name} refers to {ref}, which is not there"
            seen += 1
    assert seen > 40


def test_the_interface_is_served_with_the_right_types(monkeypatch):
    import server
    monkeypatch.setitem(server.SETTINGS, "api_key", "")
    c = TestClient(server.app)
    page = c.get("/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    script, font = c.get("/app/main.js"), c.get("/fonts/atkinson-next-latin.woff2")
    assert "javascript" in script.headers["content-type"] and font.headers["content-type"] == "font/woff2"
    assert script.headers["cache-control"] == "no-cache"                          # an update shows at the next visit
