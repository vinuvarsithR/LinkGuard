"""Connected SharePoint and Google Drive libraries: connecting, the local copy, scans, and putting fixes back."""
import csv
import io
import json
import re
import time

import docx
import pytest

import server
from team import graph
from team.common import Problem
from team.connections import local_names, safe_name
from team.sources import RemoteFile, gdrive, sharepoint
from tests import fake_google, fake_microsoft
from tests.fake_google import FOLDER, KEY_FILE, ROBOT, document, text
from tests.fake_microsoft import CLIENT, HOST, SECRET, TENANT, serve

SITE = f"https://{HOST}/sites/HR"
DOCS = SITE + "/Shared%20Documents"
SHAREPOINT = {"tenant_id": TENANT, "client_id": CLIENT, "client_secret": SECRET, "site_url": SITE}
OLD, NEW = "https://old.example/form", "https://new.example/form"


@pytest.fixture
def microsoft(monkeypatch):
    fake = fake_microsoft.FakeMicrosoft()
    running, base = serve(fake.app)
    monkeypatch.setattr(graph, "LOGIN", base + "/login")
    monkeypatch.setattr(graph, "GRAPH", base + "/v1.0")
    yield fake
    running.should_exit = True
    assert fake.library.leaks == []            # our token never went anywhere but to Graph


@pytest.fixture
def google(monkeypatch):
    fake = fake_google.FakeGoogle()
    running, base = serve(fake.app)
    for name, path in (("TOKEN", "/token"), ("DRIVE", "/drive/v3"), ("UPLOAD", "/upload/drive/v3"), ("DOCS", "/docs/v1")):
        monkeypatch.setattr(gdrive, name, base + path)
    yield fake
    running.should_exit = True
    assert fake.leaks == []


@pytest.fixture
def no_internet(monkeypatch):
    """Only the stand-ins above can be reached. Returns the addresses that a scan asked for on the open web."""
    from pipeline import check, discover
    asked = []

    def fetch(self, url, ua=None, max_hops=8):
        if re.search(r"/[a-z]{25}$", url):                       # the made-up address that unmasks pages which never say 404
            return check.Fetch(url=url, final_url=url, status=404, chain=[[404, url]])
        asked.append(url)
        return check.Fetch(url=url, final_url=url, status=404 if "old." in url else 200, title="Leave", text="Leave form " * 9,
                           chain=[[200, url]])
    monkeypatch.setattr(check.Checker, "fetch", fetch)
    monkeypatch.setattr(check.Checker, "network_ok", lambda self: True)
    monkeypatch.setattr(check.Checker, "wayback", lambda self, url, ts="": asked.append("archive.org " + url) or {})
    monkeypatch.setattr(discover, "archived_redirects", lambda ck, url: asked.append("archive.org " + url) or [])
    monkeypatch.setattr(discover, "sitemap_candidates", lambda ck, url: asked.append("sitemap " + url) or [])
    return asked


def word(*links) -> bytes:
    """A Word document with these links in it."""
    d = docx.Document()
    for url in links:
        p = d.add_paragraph("See ")
        r = p.part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True)
        h = docx.oxml.parse_xml(
            '<w:hyperlink xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.'
            f'openxmlformats.org/officeDocument/2006/relationships" r:id="{r}"><w:r><w:t>the form</w:t></w:r></w:hyperlink>')
        p._p.append(h)
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def links_in(content: bytes) -> list[str]:
    d = docx.Document(io.BytesIO(content))
    return sorted(r.target_ref for r in d.part.rels.values() if r.is_external)


def connect(client, name="HR site", kind="sharepoint", allow_write=False, **settings) -> dict:
    form = dict(SHAREPOINT) if kind == "sharepoint" else {"service_account_json": KEY_FILE, "folder_url": FOLDER}
    r = client.post("/api/connections", json={"type": kind, "name": name, "allow_write": allow_write, "settings": form | settings})
    assert r.status_code == 200, r.text
    return r.json()


def scan(client, connection: dict) -> dict:
    """Scan the library through the web API; the finished report, with its documents by name."""
    r = client.post("/api/run", json={"mode": "connection", "connection_id": connection["id"]})
    assert r.status_code == 200, r.text
    return finished(client, r.json()["run_id"])


def finished(client, run_id: str) -> dict:
    run = server.get_run(run_id)
    until = time.time() + 30
    while not run.done and time.time() < until:
        time.sleep(0.02)
    s = client.get(f"/api/state/{run_id}").json()
    s["by_name"] = {d.get("remote_path", d["name"]): d for d in s["documents"]}
    s["by_url"] = {r["url"]: r for r in s["results"].values()}
    s["events"] = run.events
    return s


def copy_of(site, connection: dict) -> dict[str, bytes]:
    root = site.team.work / "mirrors" / str(connection["id"])
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


# ---------------------------------------------------------------- connecting

@pytest.mark.parametrize("pasted, path", [
    (SITE, "/sites/HR"),
    ("contoso.sharepoint.com/sites/HR/", "/sites/HR"),
    (SITE + "/Shared%20Documents/Forms/AllItems.aspx?id=%2Fsites%2FHR", "/sites/HR/Shared Documents"),
    (SITE + "/_layouts/15/viewlsts.aspx", "/sites/HR"),
    (f"https://{HOST}/:w:/s/HR/EaBcD?e=4%3aXy", "/sites/HR"),
    (f"https://{HOST}/:w:/r/sites/HR/Shared%20Documents/a.docx?d=w1", "/sites/HR/Shared Documents/a.docx"),
    ("https://contoso-my.sharepoint.com/personal/asha_contoso_com", "/personal/asha_contoso_com"),
])
def test_people_paste_any_sharepoint_address(pasted, path):
    assert sharepoint.site_address(pasted)[1] == path


@pytest.mark.parametrize("bad", ["", "HR", "https://example.com/sites/HR", "https://contoso.sharepoint.com.evil.example/x",
                                 "https://evil.example/contoso.sharepoint.com", "http://[::1"])
def test_other_addresses_are_refused(bad):
    with pytest.raises(Problem):
        sharepoint.site_address(bad)


def test_connecting_sharepoint(site, microsoft):
    admin = site()
    r = admin.post("/api/connections/test", json={"type": "sharepoint", "settings": SHAREPOINT | {"site_url": DOCS + "/Policies"}})
    assert r.json() == {"ok": True, "libraries": ["Documents", "Forms"],
                        "message": "Found the site Human Resources with 2 libraries"}
    c = connect(admin)
    assert c["place"] == f"{HOST}/sites/HR, Documents" and c["allow_write"] is False and c["last_sync_at"] == ""
    assert c["settings"] == {"tenant_id": TENANT, "client_id": CLIENT, "site_url": SITE, "library": "Documents", "folder": "",
                             "has_secret": True}
    everything = json.dumps(admin.get("/api/connections").json()) + json.dumps(admin.get("/api/activity").json())
    assert SECRET not in everything and SECRET.encode() not in (site.team.work / "team.db").read_bytes()


@pytest.mark.parametrize("wrong, field, says", [
    ({"client_secret": "nope"}, "client_secret", "not its Secret ID"),
    ({"tenant_id": "other.onmicrosoft.com"}, "tenant_id", "no organisation"),
    ({"client_id": "99999999"}, "client_id", "no app"),
    ({"client_secret": ""}, "client_secret", "Enter the client secret"),
    ({"tenant_id": "a/b"}, "tenant_id", "Enter the tenant ID"),
    ({"site_url": SITE.replace("HR", "Sales")}, "site_url", "no site at"),
    ({"library": "Invoices"}, "library", "This site has: Documents, Forms"),
    ({"folder": "Nope"}, "folder", "no folder Nope"),
])
def test_the_form_says_which_field_is_wrong(site, microsoft, wrong, field, says):
    r = site().post("/api/connections", json={"type": "sharepoint", "name": "HR", "settings": SHAREPOINT | wrong})
    assert r.status_code in (400, 502) and r.json()["field"] == field and says in r.json()["detail"]
    assert site().get("/api/connections").json() == []


def test_changing_a_connection_keeps_its_secret_but_only_for_the_same_app(site, microsoft):
    admin = site()
    c = connect(admin)
    url = f"/api/connections/{c['id']}"
    assert admin.patch(url, json={"name": "People team"}).json()["name"] == "People team"
    assert admin.patch(url, json={"settings": {"library": "Forms"}}).json()["place"].endswith(", Forms")
    test = {"type": "sharepoint", "id": c["id"], "settings": {k: v for k, v in SHAREPOINT.items() if k != "client_secret"}}
    assert admin.post("/api/connections/test", json=test).json()["ok"]
    r = admin.patch(url, json={"settings": {"client_id": "22222222-2222-3333-4444-555555555555"}})
    assert r.status_code == 400 and r.json()["field"] == "client_secret"


def test_only_admins_see_and_change_connections(site, microsoft):
    admin = site.admin()
    c = connect(admin)
    ravi, vera = site.person(admin, "reviewer"), site.person(admin, "viewer")
    short = ravi.get("/api/connections").json()
    assert [x["name"] for x in short] == ["HR site"] and "settings" not in short[0]
    assert vera.get("/api/connections").status_code == 403
    for method, path in (("post", ""), ("post", "/test"), ("patch", f"/{c['id']}"), ("delete", f"/{c['id']}")):
        assert ravi.request(method, "/api/connections" + path, json={}).status_code == 403


def test_connecting_google_drive(site, google):
    admin = site()
    c = connect(admin, "Drive", "gdrive", folder_url=f"https://drive.google.com/drive/folders/{FOLDER}?usp=sharing")
    assert c["place"] == "HR" and c["settings"]["robot_email"] == ROBOT and c["settings"]["has_secret"]
    assert "private_key" not in json.dumps(admin.get("/api/connections").json())
    assert set(google.tokens.values()) == {"https://www.googleapis.com/auth/drive.readonly"}      # not more than it needs


@pytest.mark.parametrize("wrong, change, field, says", [
    ({"service_account_json": "{}"}, {}, "service_account_json", "not a service account key"),
    ({"service_account_json": KEY_FILE.replace(ROBOT, "old@x.iam.gserviceaccount.com")}, {}, "service_account_json", "Make a new key"),
    ({"folder_url": "https://drive.google.com/drive/my-drive"}, {}, "folder_url", "address of the folder"),
    ({"folder_url": "1Somebody_Elses_Folder"}, {}, "folder_url", f"Share it with {ROBOT}"),
    ({}, {"docs_on": False}, "service_account_json", "Google Docs API is switched off"),
    ({"allow_write": True}, {"can_edit": False}, "allow_write", "as Editor"),
])
def test_the_google_form_says_what_is_wrong(site, google, wrong, change, field, says):
    for k, v in change.items():
        setattr(google, k, v)
    r = site().post("/api/connections", json={
        "type": "gdrive", "name": "Drive", "allow_write": wrong.pop("allow_write", False),
        "settings": {"service_account_json": KEY_FILE, "folder_url": FOLDER} | wrong})
    assert r.status_code in (400, 502) and r.json()["field"] == field and says in r.json()["detail"], r.text


# ---------------------------------------------------------------- the local copy

def test_names_fit_every_computer():
    f = lambda i, *parts, **k: RemoteFile(i, parts, "1", **k)
    assert safe_name("..") == "_" and safe_name("a/b\\c") == "a_b_c" and safe_name("con.txt") == "_con.txt"
    assert safe_name("Report. ") == "Report"
    long = safe_name("नीति " * 60 + ".docx")
    assert long.endswith(".docx") and len(long.encode()) <= 200 and long != safe_name("नीति " * 61 + ".docx")
    names = local_names([f("1", "A", "x.md"), f("2", "a", "X.md"), f("3", "Plan", native="document"), f("4", "Plan.html"),
                         f("5", "A")])
    assert len({n.casefold() for n in names.values()}) == 5                 # all different, also on Windows
    assert names["1"] == "A/x.md" and names["2"].endswith(".md") and "/" not in names["5"]


def test_only_what_changed_is_downloaded_again(site, microsoft, no_internet):
    admin, lib = site(), microsoft.library
    a = lib.put("Policies/Leave.md", b"[form](https://a.example/1)")
    b = lib.put("Policies/Travel.md", b"[form](https://a.example/2)")
    lib.put("Policies/photo.jpg", b"\xff\xd8 many bytes")
    c = connect(admin)
    s = scan(admin, c)
    assert s["sync"] == {"files": 2, "downloaded": 2, "unchanged": 0, "skipped": 0}
    assert copy_of(site, c) == {"Policies/Leave.md": lib.items[a]["content"], "Policies/Travel.md": lib.items[b]["content"],
                                "Policies/photo.jpg": b""}
    assert sorted(lib.downloads) == ["Leave.md", "Travel.md"]
    [listed] = admin.get("/api/connections").json()
    assert listed["files"] == 2 and listed["last_sync_at"] and listed["error"] == ""
    stages = [e["data"].get("stage") for e in s["events"] if e["kind"] == "stage"]
    assert stages.index("sync") < stages.index("extract")

    lib.downloads.clear()
    lib.save(a, b"[form](https://a.example/3)")
    s = scan(admin, c)
    assert s["sync"] == {"files": 2, "downloaded": 1, "unchanged": 1, "skipped": 0} and lib.downloads == ["Leave.md"]
    assert set(s["by_url"]) == {"https://a.example/2", "https://a.example/3"}


def test_renames_and_deletions_are_followed_without_downloading(site, microsoft, no_internet):
    admin, lib = site(), microsoft.library
    a, b = lib.put("One/a.md", b"[x](https://a.example/a)"), lib.put("One/b.md", b"[x](https://a.example/b)")
    gone = lib.put("Old/z.md", b"[x](https://a.example/z)")
    c = connect(admin)
    scan(admin, c)
    lib.downloads.clear()
    # renaming gives the document itself a new version, renaming its folder does not
    lib.items[a]["name"], lib.items[b]["name"] = "b.md", "a.md"
    lib.items[lib.items[a]["up"]]["name"] = "Two"
    del lib.items[gone]
    s = scan(admin, c)
    assert copy_of(site, c) == {"Two/b.md": b"[x](https://a.example/a)", "Two/a.md": b"[x](https://a.example/b)"}
    assert lib.downloads == [] and s["sync"]["unchanged"] == 2
    assert not (site.team.work / "mirrors" / str(c["id"]) / "Old").exists()


def test_documents_that_cannot_be_read_are_listed_with_the_reason(site, microsoft, no_internet):
    admin, lib = site(), microsoft.library
    lib.put("ok.md", b"[x](https://a.example/a)")
    lib.items[lib.put("huge.docx", b"x")]["size"] = 2_000_000_000
    lib.items[lib.put("virus.docx", b"x")]["malware"] = True
    lib.items[lib.put("denied.docx", b"x")]["refuse"] = True
    s = scan(admin, connect(admin))
    why = {k: (d["status"], d.get("why")) for k, d in s["by_name"].items()}
    assert why["ok.md"] == ("ok", None)
    assert why["huge.docx"] == ("skipped", "it is larger than 100 MB")
    assert why["virus.docx"] == ("skipped", "SharePoint reports malware in it")
    assert why["denied.docx"][0] == "skipped" and "404" in why["denied.docx"][1]
    assert s["sync"] == {"files": 4, "downloaded": 1, "unchanged": 0, "skipped": 3}


def test_a_listing_that_breaks_off_deletes_nothing(site, microsoft, no_internet, monkeypatch):
    monkeypatch.setattr("team.web.TRIES", 2)
    admin, lib = site(), microsoft.library
    for n in range(8):
        lib.put(f"{n}.md", b"[x](https://a.example/a)")
    c = connect(admin)
    scan(admin, c)
    before = copy_of(site, c)
    lib.broken_page = 3
    s = scan(admin, c)
    assert s["error"] == "Microsoft is busy. Try again later." and copy_of(site, c) == before
    assert admin.get("/api/connections").json()[0]["error"] == s["error"]
    lib.broken_page = None
    assert "error" not in scan(admin, c) and admin.get("/api/connections").json()[0]["error"] == ""


def test_one_folder_of_a_library(site, microsoft, no_internet):
    admin, lib = site(), microsoft.library
    lib.put("Policies/HR/a.md", b"[x](../../Other/b.md) [y](deep/c.md)")
    lib.put("Policies/HR/deep/c.md", b"nothing")
    lib.put("Other/b.md", b"[x](https://a.example/b)")
    c = connect(admin, folder="/Policies/HR/")
    assert c["place"].endswith(", Documents/Policies/HR")
    s = scan(admin, c)
    assert set(copy_of(site, c)) == {"Policies/HR/a.md", "Policies/HR/deep/c.md"}
    # the link leads out of the connected folder, but is it broken? The library knows
    assert s["by_url"]["deep/c.md"]["label"] == "OK"


def test_busy_services_are_waited_for(site, microsoft, no_internet):
    admin = site()
    microsoft.library.put("a.md", b"[x](https://a.example/a)")
    c = connect(admin)
    microsoft.busy = 4
    assert "error" not in scan(admin, c) and microsoft.busy == 0


# ---------------------------------------------------------------- scanning

def test_links_into_the_library_are_looked_up_there(site, microsoft, no_internet):
    admin, lib = site(), microsoft.library
    lib.put("Archive/2026/Budget.docx", word())
    lib.put("Policies/Travel.docx", word())
    share = f"https://{HOST}/:w:/s/HR/EaBcD"
    lib.shared.add(share)
    links = {
        "travel.DOCX": "OK",                                      # SharePoint does not care about upper and lower case
        "../policies/Travel.docx#fares": "OK",
        "Missing.docx": "LOCAL_MISSING",
        "../../../etc/passwd": "NOT_CHECKED",                     # not a file of the library: not even looked at
        "/etc/passwd": "NOT_CHECKED",
        f"{DOCS}/Policies/Travel.docx?web=1": "OK",
        f"https://{HOST}/:w:/r/sites/HR/Shared%20Documents/Policies/Travel.docx?d=w1&csf=1": "OK",
        f"{DOCS}/Policies/Budget.docx": "HARD_BROKEN",            # moved to Archive/2026
        share: "OK",
        f"https://{HOST}/sites/Sales/Prices.docx": "OK",          # another site: asked like any page (the stand-in says yes)
    }
    lib.put("Policies/Index.docx", word(*links))
    s = scan(admin, connect(admin))
    assert {u: r["label"] for u, r in s["by_url"].items()} == links
    [new] = s["remedies"][f"{DOCS}/Policies/Budget.docx"]["candidates"]
    assert new["url"] == f"{DOCS}/Archive/2026/Budget.docx" and new["bucket"] == "SUGGEST" and new["unverified"]
    assert no_internet == [f"https://{HOST}/sites/Sales/Prices.docx"]         # and nothing about them went to archive.org


def test_a_report_shows_the_library_not_the_copy(site, microsoft, no_internet):
    admin = site()
    microsoft.library.put("Policies/Leave.docx", word(OLD))
    s = scan(admin, connect(admin))
    [d] = s["documents"]
    assert d["remote_path"] == "Policies/Leave.docx" and d["web_url"] == DOCS + "/Policies/Leave.docx"
    assert s["source"] == {"type": "sharepoint", "name": "HR site", "connection_id": 1}
    rows = list(csv.reader(io.StringIO(admin.get(f"/api/download/{s['id']}/all_links.csv").text)))
    assert rows[1][0] == d["web_url"]


def test_addresses_of_shared_documents_never_go_to_the_archive(site, no_internet):
    """Such an address is often all it takes to open the document."""
    from pipeline.check import Checker
    ck = Checker(check_network=False)
    for url in (f"https://{HOST}/:w:/s/HR/EaBcD", "https://docs.google.com/document/d/1abc/edit", "https://1drv.ms/w/s!A",
                "https://www.dropbox.com/s/abc/plan.docx"):
        assert not ck.outside_allowed(url), url
    assert ck.outside_allowed("https://www.google.com/about") and ck.outside_allowed("https://notsharepoint.com/x")


def test_a_page_behind_a_sign_in_is_not_called_moved(monkeypatch):
    from pipeline import check
    ck = check.Checker(check_network=False)
    login = "https://login.microsoftonline.com/common/oauth2/authorize?client_id=1"
    monkeypatch.setattr(ck, "fetch", lambda url, ua=None: check.Fetch(
        url=url, final_url=login, status=200, title="Sign in to your account", text="Sign in " * 50, chain=[[302, url], [200, login]]))
    r = check.classify(ck, "k", f"https://{HOST}/sites/HR/a.docx", "web")
    assert (r.label, r.group) == ("BLOCKED", "unknown")
    assert check.classify(ck, "k", login, "web", light=True).label != "BLOCKED"        # the sign-in page itself is a page


def test_a_scheduled_scan_of_a_library(site, microsoft, no_internet):
    admin = site()
    microsoft.library.put("a.md", f"[x]({OLD})".encode())
    c = connect(admin)
    r = admin.post("/api/schedules", json={
        "name": "HR policies", "source": {"type": "connection", "connection_id": c["id"], "name": "x"}, "repeat": "daily",
        "time": "08:00", "timezone": "Asia/Kolkata", "alert": "never", "recipients": []})
    assert r.status_code == 200 and r.json()["source"] == {"type": "connection", "connection_id": 1, "name": "HR site"}
    r = admin.delete(f"/api/connections/{c['id']}")
    assert r.status_code == 409 and "HR policies" in r.json()["detail"]
    run = server.launch_scheduled(dict(site.team.schedules.get(1)) | {"name": "HR policies"})
    s = finished(admin, run.id)
    assert "error" not in s and s["by_url"][OLD]["group"] == "broken" and s["started_by"]["kind"] == "schedule"
    admin.delete("/api/schedules/1")
    assert admin.delete(f"/api/connections/{c['id']}").json() == {"ok": True}
    assert copy_of(site, c) == {} and admin.get("/api/connections").json() == []


# ---------------------------------------------------------------- putting fixes back into SharePoint

def approve(client, s: dict, *pairs) -> dict:
    keys = {r["url"]: k for k, r in s["results"].items()}
    r = client.post(f"/api/apply/{s['id']}", json={"approvals": [{"key": keys[old], "url": new} for old, new in pairs]})
    assert r.status_code == 200, r.text
    return r.json()


def status(client, s: dict) -> dict:
    r = client.get(f"/api/originals/{s['id']}")
    assert r.status_code == 200, r.text
    return {f["file"]: f["status"] for f in r.json()["files"]}


def act(client, s: dict, what: str, **body) -> dict:
    r = client.post(f"/api/originals/{s['id']}/{what}", json=body)
    assert r.status_code == 200, r.text
    return {f["file"]: f["status"] for f in r.json()["results"]}


def ready(site, microsoft, content=None):
    """A scanned library with one document whose fix is approved: (client, report, item id, original content)."""
    admin, original = site(), content or word(OLD, "https://a.example/ok")
    item = microsoft.library.put("Policies/Leave.docx", original)
    s = scan(admin, connect(admin, allow_write=True))
    assert approve(admin, s, (OLD, NEW))["changes"][0]["status"] == "applied"
    assert status(admin, s) == {"Policies/Leave.docx": "ready"}
    return admin, s, item, original


def test_fixes_go_back_into_sharepoint_and_out_again(site, microsoft, no_internet):
    admin, s, item, original = ready(site, microsoft)
    lib = microsoft.library
    assert act(admin, s, "replace") == {"Policies/Leave.docx": "replaced"}
    assert links_in(lib.items[item]["content"]) == ["https://a.example/ok", NEW]
    assert status(admin, s) == {"Policies/Leave.docx": "replaced"}
    assert act(admin, s, "replace", files=["Policies/Leave.docx"]) == {"Policies/Leave.docx": "already replaced"}
    assert act(admin, s, "undo") == {"Policies/Leave.docx": "restored"} and lib.items[item]["content"] == original
    assert status(admin, s) == {"Policies/Leave.docx": "ready"}
    assert act(admin, s, "replace") == {"Policies/Leave.docx": "replaced"}          # and it can be done again
    log = (server.RUNS / s["id"] / "replace_log.csv").read_text().splitlines()
    assert [x.split(",")[1] for x in log[1:]] == ["replace", "undo", "replace"]


def test_big_documents_go_up_in_pieces(site, microsoft, no_internet, monkeypatch):
    monkeypatch.setattr(sharepoint, "CHUNK", 320 * 1024)
    import os
    import zipfile
    raw = io.BytesIO(word(OLD))
    with zipfile.ZipFile(raw, "a") as z:
        z.writestr("word/media/photo.bin", os.urandom(1_000_000))
    admin, s, item, _ = ready(site, microsoft, raw.getvalue())
    assert act(admin, s, "replace") == {"Policies/Leave.docx": "replaced"}
    assert links_in(microsoft.library.items[item]["content"]) == [NEW]


def test_somebody_elses_edit_is_never_overwritten(site, microsoft, no_internet):
    admin, s, item, _ = ready(site, microsoft)
    lib, theirs = microsoft.library, word(OLD, "https://a.example/new-paragraph")
    lib.save(item, theirs)
    assert status(admin, s) == {"Policies/Leave.docx": "changed"}
    assert "edited after the scan" in act(admin, s, "replace", files=["Policies/Leave.docx"])["Policies/Leave.docx"]
    assert lib.items[item]["content"] == theirs


def test_an_edit_in_the_very_last_moment_wins(site, microsoft, no_internet, monkeypatch):
    admin, s, item, _ = ready(site, microsoft)
    lib, theirs, real = microsoft.library, word(OLD, "https://a.example/theirs"), sharepoint.SharePoint.upload

    def upload(self, f, content):
        lib.save(item, theirs)
        return real(self, f, content)
    monkeypatch.setattr(sharepoint.SharePoint, "upload", upload)
    assert "edited after the scan" in act(admin, s, "replace")["Policies/Leave.docx"]
    assert lib.items[item]["content"] == theirs


def test_a_changed_column_does_not_count_as_an_edit(site, microsoft, no_internet):
    admin, s, item, _ = ready(site, microsoft)
    microsoft.library.touch(item)                         # a new version number, but the same content
    assert status(admin, s) == {"Policies/Leave.docx": "ready"}
    assert act(admin, s, "replace") == {"Policies/Leave.docx": "replaced"}


def test_undo_after_somebody_edited(site, microsoft, no_internet):
    admin, s, item, original = ready(site, microsoft)
    act(admin, s, "replace")
    theirs = word(NEW, "https://a.example/more")
    microsoft.library.save(item, theirs)
    assert status(admin, s) == {"Policies/Leave.docx": "changed"}
    assert act(admin, s, "undo")["Policies/Leave.docx"].startswith("skipped: the file was edited after LinkGuard")
    assert microsoft.library.items[item]["content"] == theirs
    assert act(admin, s, "undo", force=True) == {"Policies/Leave.docx": "restored"}
    assert microsoft.library.items[item]["content"] == original
    [kept] = (server.RUNS / s["id"] / "undo_saved" / "Policies").iterdir()
    assert kept.read_bytes() == theirs


def test_sharepoint_changes_office_files_when_it_saves_them(site, microsoft, no_internet):
    """It writes the library's columns into the document, so what comes back is not byte for byte what went up."""
    admin, s, item, _ = ready(site, microsoft)
    microsoft.library.on_save = lambda content: content + b"PROPERTIES"
    act(admin, s, "replace")
    assert status(admin, s) == {"Policies/Leave.docx": "replaced"}
    microsoft.library.touch(item)
    assert status(admin, s) == {"Policies/Leave.docx": "replaced"}
    assert act(admin, s, "undo") == {"Policies/Leave.docx": "restored"}
    assert status(admin, s) == {"Policies/Leave.docx": "ready"}


def test_more_fixes_later(site, microsoft, no_internet):
    admin = site()
    other = "https://old.example/other"
    item = microsoft.library.put("Leave.docx", word(OLD, other))
    s = scan(admin, connect(admin, allow_write=True))
    approve(admin, s, (OLD, NEW))
    act(admin, s, "replace")
    scan(admin, {"id": 1})                                            # meanwhile LinkGuard's copy has the fixed document
    approve(admin, s, (other, "https://new.example/other"))
    assert status(admin, s) == {"Leave.docx": "update"}
    assert act(admin, s, "replace") == {"Leave.docx": "updated"}
    assert links_in(microsoft.library.items[item]["content"]) == [NEW, "https://new.example/other"]


def test_reasons_why_a_document_cannot_be_saved(site, microsoft, no_internet):
    admin, s, item, original = ready(site, microsoft)
    microsoft.library.items[item]["locked"] = True
    assert "has this document open" in act(admin, s, "replace")["Policies/Leave.docx"]
    microsoft.may_write = False
    assert "Sites.ReadWrite.All" in act(admin, s, "replace")["Policies/Leave.docx"]
    assert microsoft.library.items[item]["content"] == original
    del microsoft.library.items[item]
    assert status(admin, s) == {"Policies/Leave.docx": "missing"}


def test_a_lost_answer_is_not_a_lost_change(site, microsoft, no_internet, monkeypatch):
    """The connection breaks right after SharePoint saved the document. LinkGuard must know that it did, for the undo."""
    import httpx
    admin, s, item, original = ready(site, microsoft)
    real, sent = httpx.Client.put, []

    def put(self, *a, **k):
        sent.append(real(self, *a, **k)) if len(sent) else sent.append(None)      # the first one does not even arrive
        raise httpx.ReadTimeout("timed out")
    monkeypatch.setattr(httpx.Client, "put", put)
    assert "nothing was changed" in act(admin, s, "replace")["Policies/Leave.docx"]
    assert microsoft.library.items[item]["content"] == original
    assert act(admin, s, "replace") == {"Policies/Leave.docx": "replaced"}


def test_one_document_the_service_refuses_to_show(site, microsoft, no_internet):
    admin = site()
    a, _ = microsoft.library.put("a.docx", word(OLD)), microsoft.library.put("b.docx", word(OLD))
    s = scan(admin, connect(admin, allow_write=True))
    approve(admin, s, (OLD, NEW))
    microsoft.library.items[a]["hidden"] = True
    rows = {f["file"]: f for f in admin.get(f"/api/originals/{s['id']}").json()["files"]}
    assert rows["a.docx"]["status"] == "error" and "403" in rows["a.docx"]["why"] and rows["b.docx"]["status"] == "ready"
    assert act(admin, s, "replace") == {"b.docx": "replaced"}


def test_a_read_only_connection_stays_read_only(site, microsoft, no_internet):
    admin = site()
    microsoft.library.put("Leave.docx", word(OLD))
    c = connect(admin)
    s = scan(admin, c)
    approve(admin, s, (OLD, NEW))
    r = admin.post(f"/api/originals/{s['id']}/replace", json={})
    assert r.status_code == 403 and "only read this library" in r.json()["detail"]
    admin.patch(f"/api/connections/{c['id']}", json={"allow_write": True})
    server.runs.clear()                                               # after a restart, the report is read from disk
    assert act(admin, s, "replace") == {"Leave.docx": "replaced"}


def test_approving_a_document_that_is_gone(site, microsoft, no_internet):
    """An older report, while a newer scan already followed a deletion."""
    admin, lib = site(), microsoft.library
    a, _ = lib.put("a.docx", word(OLD)), lib.put("b.docx", word(OLD))
    c = connect(admin)
    s = scan(admin, c)
    del lib.items[a]
    scan(admin, c)
    changes = {x["file"]: x["status"] for x in approve(admin, s, (OLD, NEW))["changes"]}
    assert changes == {"a.docx": "failed: the document was moved or deleted after the scan; scan again", "b.docx": "applied"}


# ---------------------------------------------------------------- Google Drive

def test_scanning_google_drive(site, google, no_internet):
    admin = site()
    google.put("Policies/Leave.docx", word(OLD))
    google.put("Policies/Leave.docx", word("https://a.example/second"))          # Drive allows the same name twice
    google.put("Policies/Photo.png", b"png", "image/png")
    google.put("Policies/Map", b"", fake_google.APPS + "map")                    # nothing to read in it
    sheet = google.put("Numbers", b"", fake_google.APPS + "spreadsheet")
    google.files[sheet]["export"] = word(OLD)                                    # (its format does not matter here)
    secret = google.put("secret.docx", word(OLD))
    google.files[secret]["no_download"] = True
    binned = google.put("bin.docx", word())
    google.files[binned]["trashed"] = True
    google.put("Guide", document("Guide", text("Ask ", ("HR", "https://a.example/hr"), "\n"), text(
        ("form", f"https://docs.google.com/document/d/{binned}/edit"), " or ", {"chip": f"https://drive.google.com/file/d/{sheet}/view"},
        ("x", "https://docs.google.com/document/d/1Somebody_Elses_Document/edit"), "\n")))
    c = connect(admin, "Drive", "gdrive")
    s = scan(admin, c)
    assert "error" not in s and sorted(d["remote_path"] for d in s["documents"]) == [
        "Guide", "Numbers", "Policies/Leave.docx", "Policies/Leave.docx", "secret.docx"]
    assert s["by_name"]["Guide"]["doc_type"] == "gdoc" and s["by_name"]["Numbers"]["doc_type"] == "gsheet"
    assert s["by_name"]["secret.docx"]["why"] == "its owner does not allow downloads"
    labels = {u: r["label"] for u, r in s["by_url"].items()}
    assert labels[f"https://docs.google.com/document/d/{binned}/edit"] == "HARD_BROKEN"           # in the bin
    assert labels[f"https://drive.google.com/file/d/{sheet}/view"] == "OK"
    assert labels["https://docs.google.com/document/d/1Somebody_Elses_Document/edit"] == "OK"     # asked on the web
    assert not any(u.startswith("archive.org https://d") for u in no_internet)
    google.downloads.clear()
    assert scan(admin, c)["sync"]["downloaded"] == 0 and google.downloads == []


def test_a_folder_that_is_no_longer_shared(site, google, no_internet):
    """Google then answers with an empty list, not with an error. That must not look like an empty folder."""
    admin = site()
    google.put("a.docx", word(OLD))
    c = connect(admin, "Drive", "gdrive")
    scan(admin, c)
    before = copy_of(site, c)
    google.files = {}
    assert ROBOT in scan(admin, c)["error"] and copy_of(site, c) == before


def test_fixes_go_back_into_files_on_drive(site, google, no_internet):
    admin, original = site(), word(OLD)
    item = google.put("Policies/Leave.docx", original)
    s = scan(admin, connect(admin, "Drive", "gdrive", allow_write=True))
    approve(admin, s, (OLD, NEW))
    assert act(admin, s, "replace") == {"Policies/Leave.docx": "replaced"}
    assert links_in(google.files[item]["content"]) == [NEW]
    assert status(admin, s) == {"Policies/Leave.docx": "replaced"}
    assert act(admin, s, "undo") == {"Policies/Leave.docx": "restored"} and google.files[item]["content"] == original
    google.save(item, word("https://a.example/theirs"))
    assert status(admin, s) == {"Policies/Leave.docx": "changed"}
    assert "edited after the scan" in act(admin, s, "replace", files=["Policies/Leave.docx"])["Policies/Leave.docx"]


def guide() -> dict:
    """A Google Doc with the old link in every kind of place."""
    red = {"foregroundColor": "red", "underline": False}
    cell = {"content": [text(("form", OLD), "\n", start=60)]}
    footer = {"f1": {"content": [text("See ", ("form", OLD), "\n", start=0)]}}
    second = {"tabProperties": {"tabId": "t.1"}, "documentTab": {"body": {"content": [text(("form", OLD), "\n")]}}}
    child = {"tabProperties": {"tabId": "t.2"}, "documentTab": {"body": {"content": [text(("form", OLD), "\n")]}}}
    return document("Guide", text("Leave 😀\n", style="HEADING_1"),
                    text("The ", ("leave ", OLD, red), ("form", OLD, red | {"bold": True}), " and ", ("more", "https://a.example/ok"),
                         "\n", start=20),
                    {"table": {"tableRows": [{"tableCells": [cell]}]}},
                    text({"chip": OLD}, "\n", start=80), more_tabs=[second | {"childTabs": [child]}], footers=footer)


def addresses(doc: dict) -> list[str]:
    return [url for _, _, _, url, pieces in gdrive.links_of(doc) for _ in pieces]


def test_links_in_google_docs_are_changed_in_place(site, google, no_internet):
    admin = site()
    item = google.put("Guide", guide())
    before = json.dumps(google.docs[item]["tabs"], sort_keys=True)
    s = scan(admin, connect(admin, "Drive", "gdrive", allow_write=True))
    assert len([o for o in s["occurrences"] if o["url"] == OLD]) == 6       # the chip is found too
    approve(admin, s, (OLD, NEW))
    google.typing = 1                                                       # a colleague is faster the first time
    assert act(admin, s, "replace") == {"Guide.html": "replaced"}
    doc = google.docs[item]
    assert addresses(doc).count(NEW) == 6 and OLD not in addresses(doc) and "https://a.example/ok" in addresses(doc)
    styles = [e["textRun"]["textStyle"] for e in fake_google.runs(doc, "t.0", "") if "link" in e["textRun"]["textStyle"]]
    assert styles[0] == {"foregroundColor": "red", "underline": False, "link": {"url": NEW}}      # looks as before
    assert styles[1]["bold"] and "foregroundColor" not in styles[2]
    assert doc["tabs"][0]["documentTab"]["body"]["content"][4]["paragraph"]["elements"][0]["richLink"]     # by hand
    assert status(admin, s) == {"Guide.html": "replaced"}

    google.edited(item)                                                     # other edits do not matter
    assert status(admin, s) == {"Guide.html": "replaced"}
    assert act(admin, s, "undo") == {"Guide.html": "restored"}
    assert json.dumps(google.docs[item]["tabs"], sort_keys=True) == before


def test_a_lost_answer_from_google_docs(site, google, no_internet, monkeypatch):
    from team.web import Unreachable
    admin = site()
    item = google.put("Guide", document("Guide", text(("form", OLD), "\n")))
    s = scan(admin, connect(admin, "Drive", "gdrive", allow_write=True))
    approve(admin, s, (OLD, NEW))
    real, lost = gdrive.Google.call, []

    def call(self, method, url, **k):
        r = real(self, method, url, **k)
        if method == "POST" and not lost:
            lost.append(r)
            raise Unreachable("Google could not be reached. Try again later.")
        return r
    monkeypatch.setattr(gdrive.Google, "call", call)
    assert act(admin, s, "replace") == {"Guide.html": "replaced"} and addresses(google.docs[item]) == [NEW]
    lost.clear()
    assert act(admin, s, "undo") == {"Guide.html": "restored"} and addresses(google.docs[item]) == [OLD]


def test_undo_in_google_docs_leaves_other_peoples_links_alone(site, google, no_internet):
    admin = site()
    item = google.put("Guide", document("Guide", text(("form", OLD), "\n"), text(("other", "https://a.example/x"), "\n", start=20)))
    s = scan(admin, connect(admin, "Drive", "gdrive", allow_write=True))
    approve(admin, s, (OLD, NEW))
    act(admin, s, "replace")
    body = google.docs[item]["tabs"][0]["documentTab"]["body"]["content"]
    body.append(text(("form", NEW), "\n", start=40))                        # a colleague adds the new link as well
    assert act(admin, s, "undo")["Guide.html"].startswith("skipped: some of these links")
    assert addresses(google.docs[item]).count(NEW) == 2
    assert act(admin, s, "undo", force=True) == {"Guide.html": "restored"}
    assert addresses(google.docs[item]) == [OLD, "https://a.example/x", NEW]


def test_another_address_for_the_same_link(site, google, no_internet):
    admin = site()
    item = google.put("Guide", document("Guide", text(("form", OLD), "\n")))
    s = scan(admin, connect(admin, "Drive", "gdrive", allow_write=True))
    approve(admin, s, (OLD, NEW))
    act(admin, s, "replace")
    approve(admin, s, (OLD, "https://new.example/better"))
    assert status(admin, s) == {"Guide.html": "update"} and act(admin, s, "replace") == {"Guide.html": "updated"}
    assert addresses(google.docs[item]) == ["https://new.example/better"]
    assert act(admin, s, "undo") == {"Guide.html": "restored"} and addresses(google.docs[item]) == [OLD]


def test_sheets_are_changed_by_hand(site, google, no_internet):
    admin = site()
    import openpyxl
    book, raw = openpyxl.Workbook(), io.BytesIO()
    book.active["A1"] = "form"
    book.active["A1"].hyperlink = OLD
    book.save(raw)
    google.files[google.put("Numbers", b"", fake_google.APPS + "spreadsheet")]["export"] = raw.getvalue()
    s = scan(admin, connect(admin, "Drive", "gdrive", allow_write=True))
    approve(admin, s, (OLD, NEW))
    [f] = admin.get(f"/api/originals/{s['id']}").json()["files"]
    assert f["status"] == "by_hand" and f["links"] == [{"old": OLD, "new": NEW}] and f["web_url"]
    assert act(admin, s, "replace") == {}
    assert "by hand" in act(admin, s, "replace", files=[f["file"]])[f["file"]]


# ---------------------------------------------------------------- the client

def test_the_token_goes_nowhere_else(microsoft):
    g = graph.Graph(TENANT, CLIENT, SECRET)
    for url in ("https://evil.example/v1.0/me", graph.GRAPH.replace("/v1.0", "/v1.0.evil/x")):
        with pytest.raises(Problem, match="unexpected address"):
            g.call("GET", url)
        with pytest.raises(Problem, match="unexpected address"):
            g.save(url, None, signed_in=True)


def test_a_withdrawn_token_is_renewed_once(microsoft):
    g = graph.Graph(TENANT, CLIENT, SECRET)
    assert g.call("GET", f"/sites/{HOST}:/sites/HR").status_code == 200
    microsoft.tokens.clear()
    assert g.call("GET", f"/sites/{HOST}:/sites/HR").status_code == 200
