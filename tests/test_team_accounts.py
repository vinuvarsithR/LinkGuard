"""Logins, roles and the request checks. No network needed.   Run:  python -m pytest -q"""
import os
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server
from conftest import GOOD
from team import accounts as accounts_mod
from team.access import COOKIE, RULES, need_for, others_can_reach
from team.common import Problem
from team.store import Store

def a_finished_scan(tmp_path) -> tuple[str, Path]:
    """One document with one broken link and a suggested fix, scanned earlier and saved on disk."""
    import json
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    doc = docs / "leave.md"
    doc.write_text("[form](https://old.example.org/form)\n", encoding="utf-8")
    key = "https://old.example.org/form"
    d = server.RUNS / "20260101-090000-test"
    d.mkdir(parents=True)
    (d / "results.json").write_text(json.dumps({
        "id": d.name, "folder": str(docs), "documents": [], "results": {}, "counts": {}, "summary": {}, "changes": [],
        "source": {"type": "folder", "name": "HR policies"},
        "occurrences": [{"key": key, "doc_path": str(doc), "raw_url": key, "clickable": True, "location": "line 1"}],
        "remedies": {key: {"key": key, "decision": "SUGGEST", "candidates": [{"url": "https://new.example.org/form"}]}},
    }), encoding="utf-8")
    return d.name, doc


# ---------------------------------------------------------------- one person, one laptop: nothing changes

def test_laptop_start_has_no_login(site, tmp_path):
    c = site()
    s = c.get("/api/session").json()
    assert s["login_required"] is False and s["setup_needed"] is False
    assert s["user"]["role"] == "owner" and all(s["can"].values())
    run_id, _ = a_finished_scan(tmp_path)
    r = c.post(f"/api/apply/{run_id}", json={"reviewer": "Meera", "approvals": [
        {"key": "https://old.example.org/form", "url": "https://new.example.org/form"}]})
    assert r.json()["changes"][0]["approved_by"] == "Meera"          # the name typed in the browser, as before


def test_laptop_start_refuses_other_names_for_this_computer(site):
    """DNS rebinding: a web page that points its own name at 127.0.0.1 shows that name in the Host header."""
    c = site()
    assert c.get("/api/runs", headers={"host": "evil.example.com:8000"}).status_code == 403
    for ok in ("localhost:8000", "127.0.0.1:8000", "[::1]:8000"):
        assert c.get("/api/runs", headers={"host": ok}).status_code == 200


def test_a_web_server_in_front_of_a_laptop_start_opens_no_back_door(site):
    """nginx and others talk to LinkGuard as "localhost" from the same computer, for everybody on the network."""
    c, local = site(), {"host": "localhost:8000"}
    for h in ({"x-forwarded-for": "10.0.0.7"}, {"forwarded": "for=10.0.0.7"}, {"referer": "https://linkguard.acme.com/"},
              {"origin": "https://linkguard.acme.com", "sec-fetch-site": "same-origin"}):
        for r in (c.get("/api/runs", headers=local | h), c.get("/api/session", headers=local | h),
                  c.post("/api/run", json={"mode": "live", "folder": "/"}, headers=local | h)):
            assert r.status_code == 403, h
    assert c.get("/api/runs", headers=local | {"referer": "http://localhost:8000/?run=1"}).status_code == 200


@pytest.mark.parametrize("settings, others", [
    ({"host": "127.0.0.1"}, False), ({"host": "localhost", "public_url": "http://localhost:8000"}, False), ({}, False),
    ({"host": "0.0.0.0"}, True), ({"host": "127.0.0.1", "public_url": "https://linkguard.acme.com"}, True)])
def test_public_url_means_that_others_come_in_through_a_web_server(settings, others):
    assert others_can_reach(settings) is others


def test_other_websites_cannot_show_linkguard_inside_their_own_page(site):
    c = site()
    for r in (c.get("/"), c.get("/api/runs"), c.get("/api/runs", headers={"host": "evil.example.com"})):
        assert r.headers["x-frame-options"] == "DENY"


def test_other_websites_cannot_send_requests(site):
    c = site()
    for h in ({"origin": "https://evil.example.com"}, {"origin": "null"}, {"sec-fetch-site": "cross-site"},
              {"sec-fetch-site": "same-site"}):
        r = c.post("/api/run", json={"mode": "live", "folder": "/"}, headers=h)
        assert r.status_code == 403 and "another website" in r.json()["detail"], h
    assert c.post("/api/logout", headers={"origin": "http://localhost:8000"}).status_code == 200
    assert c.post("/api/logout", headers={"sec-fetch-site": "same-origin"}).status_code == 200


# ---------------------------------------------------------------- turning logins on

def test_first_admin_on_a_laptop_turns_logins_on_for_everyone(site):
    admin = site.admin()
    me = admin.get("/api/session").json()
    assert me["login_required"] and me["user"]["email"] == "asha@acme.com" and me["can"]["manage"]
    other = site()
    assert other.get("/api/runs").status_code == 401
    s = other.get("/api/session").json()
    assert s["user"] is None and s["login_required"] and not s["setup_needed"] and not any(s["can"].values())
    r = other.post("/api/first-admin", json={"name": "Eve", "email": "eve@acme.com", "password": GOOD})
    assert r.status_code == 409


def test_first_admin_on_a_server_needs_the_console_code(site, monkeypatch):
    monkeypatch.setattr(site.team, "shared", True)
    c = site()
    assert c.get("/api/session").json()["setup_needed"] is True
    assert site.team.setup_code() in site.team.welcome(8000)
    body = {"name": "Asha", "email": "asha@acme.com", "password": GOOD}
    r = c.post("/api/first-admin", json=body | {"code": "AAAA-BBBB-CCCC"})
    assert r.status_code == 403 and r.json()["field"] == "code"
    assert c.post("/api/first-admin", json=body).status_code == 403
    r = c.post("/api/first-admin", json=body | {"code": site.team.setup_code().lower().replace("-", " ")})
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"
    assert site.team.setup_code() not in site.team.welcome(8000)


def test_setup_code_cannot_be_guessed_fast(site, monkeypatch):
    monkeypatch.setattr(site.team, "shared", True)
    c = site()
    codes = [c.post("/api/first-admin", json={"code": f"WRONG{i}"}).status_code for i in range(12)]
    assert codes[:10] == [403] * 10 and codes[10:] == [429, 429]


# ---------------------------------------------------------------- signing in

def test_sign_in_and_out(site):
    site.admin()
    c = site()
    r = c.post("/api/login", json={"email": "asha@acme.com", "password": "not this one"})
    assert r.status_code == 401
    assert c.post("/api/login", json={"email": "nobody@acme.com", "password": GOOD}).json() == r.json()   # same answer
    r = c.post("/api/login", json={"email": " Asha@ACME.com ", "password": GOOD})
    assert r.status_code == 200 and r.json()["user"]["name"] == "Asha Rao"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" not in cookie
    assert c.get("/api/runs").status_code == 200
    token = c.cookies[COOKIE]
    assert c.post("/api/logout").status_code == 200
    assert c.get("/api/runs").status_code == 401
    assert c.get("/api/runs", headers={"cookie": f"{COOKIE}={token}"}).status_code == 401     # ended on the server too


def test_cookie_is_secure_over_https(site):
    site.admin()
    c = TestClient(server.app, base_url="https://localhost")
    r = c.post("/api/login", json={"email": "asha@acme.com", "password": GOOD})
    assert "secure" in r.headers["set-cookie"].lower()


def test_guessing_passwords_is_slowed_down(site, monkeypatch):
    site.admin()
    c = site()
    bad = {"email": "asha@acme.com", "password": "wrong wrong wrong"}
    assert [c.post("/api/login", json=bad).status_code for _ in range(5)] == [401] * 5
    r = c.post("/api/login", json={"email": "asha@acme.com", "password": GOOD})      # right, but too many tries
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    later = time.time() + accounts_mod.WINDOW + 1
    monkeypatch.setattr(accounts_mod.time, "time", lambda: later)
    assert c.post("/api/login", json={"email": "asha@acme.com", "password": GOOD}).status_code == 200


def test_sessions_end_by_themselves(site, monkeypatch):
    admin = site.admin()
    real = time.time
    monkeypatch.setattr(accounts_mod.time, "time", lambda: real() + 11 * 3600)       # used again within 12 hours
    assert admin.get("/api/runs").status_code == 200
    monkeypatch.setattr(accounts_mod.time, "time", lambda: real() + 22 * 3600)       # that visit counted
    assert admin.get("/api/runs").status_code == 200
    monkeypatch.setattr(accounts_mod.time, "time", lambda: real() + 35 * 3600)       # 13 hours of nothing
    assert admin.get("/api/runs").status_code == 401


def test_real_password_hashes_are_slow_ones():
    from conftest import REAL_SCRYPT_COST
    assert REAL_SCRYPT_COST == (2 ** 15, 8, 3)                  # OWASP's Password Storage Cheat Sheet
    from team import passwords
    h = passwords.hash_password(GOOD)
    assert passwords.check_password(GOOD, h) and not passwords.check_password(GOOD + "x", h)
    assert h != passwords.hash_password(GOOD)                   # salted
    assert not passwords.check_password("", "") and not passwords.check_password("x", "md5$abc")


def test_nothing_in_the_database_lets_you_sign_in(site):
    admin = site.admin()
    r = admin.post("/api/users", json={"name": "Ravi", "email": "ravi@acme.com", "role": "viewer"})
    token = r.json()["link"].split("invite=")[1]
    dump = "\n".join(site.team.db._db.iterdump())
    assert "asha@acme.com" in dump
    for secret in (GOOD, admin.cookies[COOKIE], token):
        assert secret not in dump


# ---------------------------------------------------------------- invites, resets, passwords

@pytest.mark.skipif(os.name == "nt", reason="Windows goes by the permissions of the folder")
def test_other_accounts_on_the_server_cannot_read_the_database(tmp_path):
    work = tmp_path / "workspace"
    db = Store(work / "team.db")
    db.set_setting("public_url", "https://linkguard.acme.com")
    modes = {p.name: oct(p.stat().st_mode & 0o777) for p in (work, *work.iterdir())}
    db.close()
    assert modes.pop("workspace") == "0o700"
    assert "team.db-wal" in modes and set(modes.values()) == {"0o600"}


def test_invite_link_works_once(site):
    admin = site.admin()
    r = admin.post("/api/users", json={"name": "Ravi Kumar", "email": "ravi@acme.com", "role": "reviewer"}).json()
    assert r["user"]["status"] == "invited" and r["emailed"] is False
    token = r["link"].split("invite=")[1]
    c = site()
    assert c.get(f"/api/invite/{token}").json() == {"name": "Ravi Kumar", "email": "ravi@acme.com", "purpose": "invite"}
    short = c.post(f"/api/invite/{token}", json={"password": "short"})
    assert short.status_code == 400 and short.json()["field"] == "password"
    assert c.post(f"/api/invite/{token}", json={"password": "ravi@acme.com"}).status_code == 400
    assert c.post(f"/api/invite/{token}", json={"password": GOOD}).json()["user"]["role"] == "reviewer"
    assert site().post(f"/api/invite/{token}", json={"password": GOOD}).status_code == 404
    assert [u["status"] for u in admin.get("/api/users").json()] == ["active", "active"]


def test_reset_link_signs_the_old_sessions_out(site):
    admin = site.admin()
    ravi = site.person(admin, "reviewer", "ravi@acme.com")
    uid = next(u["id"] for u in admin.get("/api/users").json() if u["email"] == "ravi@acme.com")
    first = admin.post(f"/api/users/{uid}/link").json()["link"].split("invite=")[1]
    second = admin.post(f"/api/users/{uid}/link").json()["link"].split("invite=")[1]
    assert site().get(f"/api/invite/{first}").status_code == 404                     # only the newest link works
    c = site()
    assert c.get(f"/api/invite/{second}").json()["purpose"] == "reset"
    assert ravi.get("/api/runs").status_code == 200
    assert c.post(f"/api/invite/{second}", json={"password": "seven green ladders"}).status_code == 200
    assert ravi.get("/api/runs").status_code == 401
    assert site().post("/api/login", json={"email": "ravi@acme.com", "password": GOOD}).status_code == 401


def test_old_links_expire(site, monkeypatch):
    admin = site.admin()
    r = admin.post("/api/users", json={"name": "Ravi", "email": "ravi@acme.com", "role": "viewer"}).json()
    real = time.time
    monkeypatch.setattr(accounts_mod.time, "time", lambda: real() + 8 * 86400)
    assert site().get("/api/invite/" + r["link"].split("invite=")[1]).status_code == 404


def test_change_own_password(site):
    admin, other = site.admin(), site()
    other.post("/api/login", json={"email": "asha@acme.com", "password": GOOD})
    r = admin.post("/api/me/password", json={"current": "nope", "new": "seven green ladders"})
    assert r.status_code == 400 and r.json()["field"] == "current"
    assert admin.post("/api/me/password", json={"current": GOOD, "new": "seven green ladders"}).status_code == 200
    assert admin.get("/api/runs").status_code == 200            # this browser stays signed in
    assert other.get("/api/runs").status_code == 401            # the others do not


# ---------------------------------------------------------------- roles

def every_route(routes=None):
    for r in server.app.routes if routes is None else routes:
        inner = getattr(r, "original_router", None)        # newer FastAPI keeps included routers whole
        if inner is not None:
            yield from every_route(inner.routes)
        elif getattr(r, "path", "").startswith("/api/"):
            yield r


def test_the_only_admin_cannot_be_lost(site):
    admin = site.admin()
    me = admin.get("/api/session").json()["user"]["id"]
    for r in (admin.patch(f"/api/users/{me}", json={"role": "viewer"}),
              admin.patch(f"/api/users/{me}", json={"disabled": True}), admin.delete(f"/api/users/{me}")):
        assert r.status_code == 409 and "only admin" in r.json()["detail"]
    invited = admin.post("/api/users", json={"name": "B", "email": "b@acme.com", "role": "admin"}).json()
    assert admin.delete(f"/api/users/{me}").status_code == 409  # B has not chosen a password yet, so B can't manage
    site().post("/api/invite/" + invited["link"].split("invite=")[1], json={"password": GOOD})
    assert admin.patch(f"/api/users/{me}", json={"role": "viewer"}).status_code == 200
    assert admin.get("/api/users").status_code == 403           # and it counts from the very next request


def test_switched_off_account_is_out_at_once(site):
    admin = site.admin()
    ravi = site.person(admin, "reviewer", "ravi@acme.com")
    uid = next(u["id"] for u in admin.get("/api/users").json() if u["email"] == "ravi@acme.com")
    assert admin.patch(f"/api/users/{uid}", json={"disabled": True}).json()["user"]["status"] == "disabled"
    assert ravi.get("/api/runs").status_code == 401
    assert ravi.post("/api/login", json={"email": "ravi@acme.com", "password": GOOD}).status_code == 401
    assert admin.post(f"/api/users/{uid}/link").status_code == 409


def test_every_route_against_every_role(site):
    """Adding a route without thinking about who may call it makes this fail (or be protected by the default rule)."""
    who_may = {"/api/session": "open", "/api/login": "open", "/api/logout": "open", "/api/first-admin": "open",
               "/api/forgot-password": "open", "/api/invite/{token}": "open"}
    admin = site.admin()
    people = {"viewer": site.person(admin, "viewer"), "reviewer": site.person(admin, "reviewer"), "admin": admin}
    nobody = site()
    seen = 0
    for route in every_route():
        path = route.path
        for method in route.methods - {"HEAD"}:
            seen += 1
            url = path.replace("{user_id}", "999").replace("{run_id}", "none").replace("{name:path}", "x")
            url = url.replace("{schedule_id}", "999").replace("{connection_id}", "999").replace("{token}", "x")
            need = need_for(method, url)
            if who_may.get(path) == "open":
                assert need is None, path
                continue
            assert need is not None, f"{method} {path} is open to anyone"
            assert nobody.request(method, url).status_code == 401, (method, path)
            allowed = {"view": ("viewer", "reviewer", "admin"), "scan": ("reviewer", "admin"),
                       "approve": ("reviewer", "admin"), "schedule": ("reviewer", "admin"), "manage": ("admin",)}[need]
            for role, client in people.items():
                if role not in allowed:
                    assert client.request(method, url).status_code == 403, (role, method, path)
            if method != "GET":
                assert need != "view" or path.startswith("/api/me"), f"a viewer can call {method} {path}"
    assert seen > 20


def test_default_rules_protect_routes_nobody_listed():
    assert need_for("GET", "/api/something-new") == "view"
    assert need_for("POST", "/api/something-new") == "approve"
    assert need_for("DELETE", "/api/users/3") == "manage"
    assert need_for("HEAD", "/api/users") == "manage"
    assert RULES[-1][2] is not None


def test_odd_addresses_do_not_slip_past_the_rules(site):
    admin = site.admin()
    reviewer = site.person(admin, "reviewer")
    for path in ("/api/users%0A", "/api/users/", "//api/users", "/api//users", "/api/users%2F", "/API/users"):
        r = reviewer.get(path)
        assert r.status_code in (400, 403, 404), (path, r.status_code)


# ---------------------------------------------------------------- who approved it

def test_approver_comes_from_the_login(site, tmp_path):
    admin = site.admin()
    ravi, viewer = site.person(admin, "reviewer", "ravi@acme.com"), site.person(admin, "viewer")
    run_id, doc = a_finished_scan(tmp_path)
    fix = {"key": "https://old.example.org/form", "url": "https://new.example.org/form", "reviewer": "The CEO"}
    assert viewer.post(f"/api/apply/{run_id}", json={"approvals": [fix]}).status_code == 403
    r = ravi.post(f"/api/apply/{run_id}", json={"approvals": [fix], "reviewer": "The CEO"})
    assert r.json()["changes"][0]["approved_by"] == "Reviewer <ravi@acme.com>"
    log = (server.RUNS / run_id / "change_log.csv").read_text(encoding="utf-8")
    assert "ravi@acme.com" in log and "CEO" not in log
    r = ravi.post(f"/api/originals/{run_id}/replace", json={"reviewer": "The CEO"})
    assert r.json()["results"][0]["status"] == "replaced" and "new.example.org" in doc.read_text()
    assert r.json()["files"][0]["replaced_by"] == "Reviewer <ravi@acme.com>"
    said = [a["text"] for a in admin.get("/api/activity").json()]
    assert "Approved 1 fix in HR policies" in said and "Put fixes into 1 original file of HR policies" in said


def test_a_fix_cannot_be_a_script(site, tmp_path):
    run_id, _ = a_finished_scan(tmp_path)
    for bad in ("javascript:alert(1)", " JavaScript:alert(1)", "data:text/html,x"):
        r = site().post(f"/api/apply/{run_id}", json={"approvals": [{"key": "https://old.example.org/form", "url": bad}]})
        assert r.status_code == 400, bad


# ---------------------------------------------------------------- the old shared key, and which folders

def test_shared_key_is_for_scripts_only(site, tmp_path, monkeypatch):
    monkeypatch.setitem(server.SETTINGS, "api_key", "s3cret")
    run_id, _ = a_finished_scan(tmp_path)
    c = site()
    key = {"X-API-Key": "s3cret"}
    assert c.get("/api/runs").status_code == 401
    assert c.get("/api/runs?key=s3cret").status_code == 401                 # a key in the address ends up in logs
    assert c.get("/api/runs", headers=key).status_code == 200
    r = c.post(f"/api/apply/{run_id}", json={"approvals": []}, headers=key)
    assert r.status_code == 403 and "scripts" in r.json()["detail"]
    assert c.get("/api/users", headers=key).status_code == 403


def test_reviewers_only_scan_folders_an_admin_allowed(site, tmp_path, monkeypatch):
    admin = site.admin()
    ravi = site.person(admin, "reviewer")
    started = []
    monkeypatch.setattr(server, "launch_scan", lambda mode, folder, private, by, source=None, **k: started.append(folder)
                        or type("R", (), {"id": "r1", "folder": folder, "state": {"source": source or {"name": str(folder)}}})())
    docs = tmp_path / "shared" / "hr"
    docs.mkdir(parents=True)
    body = {"mode": "live", "folder": str(docs)}
    assert ravi.post("/api/run", json=body).status_code == 403              # nothing allowed yet
    assert admin.post("/api/run", json=body).status_code == 200
    monkeypatch.setitem(server.SETTINGS, "allowed_roots", [str(tmp_path / "shared")])
    assert ravi.post("/api/run", json=body).status_code == 200
    looked_at = []
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False, was=Path.resolve: looked_at.append(str(self)) or was(self))
    for other in (tmp_path, tmp_path / "is-this-here", "//evil/share", r"\\evil\share"):
        r = ravi.post("/api/run", json=body | {"folder": str(other)})
        assert r.status_code == 403 and "allowed_roots" in r.json()["detail"], other       # and not whether it exists
    assert not [p for p in looked_at if "evil" in p]        # Windows would sign in to that server just by looking
    up = ravi.post("/api/upload", files={"files": ("a.md", b"# hi")}).json()
    assert ravi.post("/api/run", json=body | {"folder": up["folder"]}).status_code == 200
    assert len(started) == 3


def test_problems_are_sentences():
    with pytest.raises(Problem) as e:
        accounts_mod.clean_email("not an address")
    assert e.value.to_dict() == {"detail": "'not an address' is not an email address", "field": "email"}


# ---------------------------------------------------------------- the command line

def test_the_command_line_lets_a_locked_out_admin_back_in(site, capsys):
    from team import cli
    assert cli.main(["people"]) == 0 and "no accounts" in capsys.readouterr().out
    admin = site.admin()
    site.person(admin, "viewer")
    assert cli.main(["people"]) == 0
    assert [x.split()[:3] for x in capsys.readouterr().out.splitlines()] == [
        ["asha@acme.com", "admin", "active"], ["viewer@acme.com", "viewer", "active"]]

    assert cli.main(["link", "Asha@acme.com"]) == 0
    link = capsys.readouterr().out.splitlines()[-1]
    assert link.startswith("http://localhost:8000/?invite=")
    assert site().post(f"/api/invite/{link.split('=')[1]}", json={"password": "a new long password"}).status_code == 200
    assert site().post("/api/login", json={"email": "asha@acme.com", "password": "a new long password"}).status_code == 200

    assert cli.main(["link", "nobody@acme.com"]) == 1 and "has no account" in capsys.readouterr().err
    assert cli.main(["admin", "viewer@acme.com"]) == 0 and "is an admin now" in capsys.readouterr().out
    assert cli.main(["admin", "new@acme.com", "--name", "New Person"]) == 0 and "?invite=" in capsys.readouterr().out
    assert {u["email"]: u["role"] for u in site.team.accounts.list()} == {
        "asha@acme.com": "admin", "viewer@acme.com": "admin", "new@acme.com": "admin"}


def test_logins_can_be_switched_off_again(site, capsys, monkeypatch):
    from team import cli
    site.admin()
    assert site().get("/api/runs").status_code == 401
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert cli.main(["logins-off"]) == 1 and site().get("/api/runs").status_code == 401
    assert cli.main(["logins-off", "--yes"]) == 0
    assert site().get("/api/runs").status_code == 200 and site().get("/api/session").json()["login_required"] is False
