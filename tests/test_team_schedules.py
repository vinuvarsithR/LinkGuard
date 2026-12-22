"""Scheduled scans: when they run, what counts as new, and which emails go out. No network needed."""
import datetime as dt
import time
from zoneinfo import ZoneInfo

import docx
import pytest
from docx.oxml.ns import qn

import server
from team import scheduler as scheduler_mod
from team.common import Problem
from team.schedules import clean_timing, in_words, next_run

DAILY = {"repeat": "daily", "time": "08:00", "weekdays": [0], "month_day": 1, "timezone": "Asia/Kolkata"}


def at(text: str, tz: str) -> float:
    return dt.datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(tz)).timestamp()


def following(s: dict, start: str, n: int) -> list[str]:
    t, out = at(start, s["timezone"]), []
    for _ in range(n):
        t = next_run(s, t)
        out.append(dt.datetime.fromtimestamp(t, ZoneInfo(s["timezone"])).strftime("%a %d %b %H:%M"))
    return out


# ---------------------------------------------------------------- when

def test_times():
    assert following(DAILY, "2026-12-22T07:59", 2) == ["Tue 22 Dec 08:00", "Wed 23 Dec 08:00"]
    assert following(DAILY, "2026-12-22T08:00", 1) == ["Wed 23 Dec 08:00"]
    weekly = DAILY | {"repeat": "weekly", "weekdays": [0, 3]}
    assert following(weekly, "2026-12-22T09:00", 3) == ["Thu 24 Dec 08:00", "Mon 28 Dec 08:00", "Thu 31 Dec 08:00"]
    last_day = DAILY | {"repeat": "monthly", "month_day": 31}
    assert following(last_day, "2026-01-31T09:00", 3) == ["Sat 28 Feb 08:00", "Tue 31 Mar 08:00", "Thu 30 Apr 08:00"]
    hourly = DAILY | {"repeat": "hourly", "time": "00:15"}
    assert following(hourly, "2026-12-22T23:15", 2) == ["Wed 23 Dec 00:15", "Wed 23 Dec 01:15"]


def test_the_clock_change_keeps_the_time_of_day():
    berlin = DAILY | {"timezone": "Europe/Berlin", "time": "08:00"}
    assert following(berlin, "2026-03-28T09:00", 2) == ["Sun 29 Mar 08:00", "Mon 30 Mar 08:00"]
    night = berlin | {"time": "02:30"}          # does not exist on 29 March, happens twice on 25 October
    assert following(night, "2026-03-28T12:00", 2) == ["Sun 29 Mar 03:30", "Mon 30 Mar 02:30"]
    assert following(night, "2026-10-24T12:00", 2) == ["Sun 25 Oct 02:30", "Mon 26 Oct 02:30"]
    hourly = berlin | {"repeat": "hourly", "time": "00:00"}
    t0 = at("2026-03-29T00:30", "Europe/Berlin")
    t1 = next_run(hourly, t0)
    assert [next_run(hourly, t1) - t1, next_run(hourly, t1 + 3600) - t1] == [3600, 7200]


def test_in_words():
    assert in_words(DAILY) == "Every day at 08:00"
    assert in_words(DAILY | {"repeat": "weekly", "weekdays": [0, 3]}) == "Every Monday and Thursday at 08:00"
    assert in_words(DAILY | {"repeat": "weekly", "weekdays": [0, 1, 2, 3, 4]}) == "Every weekday at 08:00"
    assert in_words(DAILY | {"repeat": "monthly", "month_day": 22}) == "On the 22nd of every month at 08:00"
    assert in_words(DAILY | {"repeat": "monthly", "month_day": 13}) == "On the 13th of every month at 08:00"
    assert in_words(DAILY | {"repeat": "monthly", "month_day": 31}) == "On the last day of every month at 08:00"
    assert in_words(DAILY | {"repeat": "hourly", "time": "00:05"}) == "Every hour at 5 minutes past"


@pytest.mark.parametrize("change, field", [
    ({"repeat": "yearly"}, "repeat"), ({"time": "25:00"}, "time"), ({"time": "8"}, "time"), ({"weekdays": []}, "weekdays"),
    ({"weekdays": [7]}, "weekdays"), ({"weekdays": "x"}, "weekdays"), ({"month_day": 32}, "month_day"),
    ({"timezone": "Mars/Base"}, "timezone"), ({"timezone": "../../etc/passwd"}, "timezone")])
def test_wrong_times_name_the_box(change, field):
    with pytest.raises(Problem) as e:
        clean_timing(DAILY | {"repeat": "weekly"} | change)
    assert e.value.field == field


# ---------------------------------------------------------------- through the web

@pytest.fixture
def docs(tmp_path):
    d = tmp_path / "HR"
    d.mkdir()
    (d / "policy.md").write_text("[form](missing-form.md) and [rules](rules.md)\n", encoding="utf-8")
    (d / "leave.md").write_text("[form](missing-form.md)\n", encoding="utf-8")
    return d


@pytest.fixture
def outbox(site, monkeypatch):
    """Collects the emails instead of sending them."""
    sent = []
    site.team.db.set_setting("email", {"method": "smtp", "host": "localhost", "port": 25, "security": "none",
                                       "username": "", "from": "LinkGuard <alerts@acme.com>"})
    monkeypatch.setattr(type(site.team.mail), "send",
                        lambda self, to, subject, text, html: sent.append((to, subject, text, html)) or "")
    return sent


def add(client, docs, **more):
    r = client.post("/api/schedules", json={"name": "HR policies", "source": {"type": "folder", "folder": str(docs)},
                                            "recipients": ["it@acme.com"], **DAILY, **more})
    assert r.status_code == 200, r.text
    return r.json()


def run_now(site, client, sid) -> dict:
    """Press "Run now" and wait for the end; the newest line of the history."""
    assert client.post(f"/api/schedules/{sid}/run").json() == {"queued": True}
    sched = site.team.scheduler
    sched.tick()
    deadline = time.time() + 20
    while sched.active and time.time() < deadline:
        time.sleep(0.02)
        sched.tick()
    assert not sched.active
    return client.get(f"/api/schedules/{sid}/history").json()[0]


def test_what_is_new_still_and_fixed(site, docs, outbox):
    c = site()
    s = add(c, docs)
    assert s["when"] == "Every day at 08:00" and s["next_run_at"] and s["last"] is None and s["created_by"]
    first = run_now(site, c, s["id"])
    assert (first["status"], first["new"], first["still"], first["fixed"], first["email"]) == ("ok", 2, 0, 0, "sent")
    to, subject, text, html = outbox.pop()
    assert to == ["it@acme.com"] and subject == "First scan of HR policies: 2 broken links"
    assert "- missing-form.md\n  File missing. In leave.md, policy.md\n" in text
    assert str(docs) not in text and str(docs) not in html          # names as people know them, not server paths

    again = run_now(site, c, s["id"])
    assert (again["new"], again["still"], again["fixed"], again["email"]) == (0, 2, 0, "") and not outbox

    (docs / "rules.md").write_text("# Rules\n[a](gone.md)\n", encoding="utf-8")
    third = run_now(site, c, s["id"])
    assert (third["new"], third["still"], third["fixed"], third["email"]) == (1, 1, 1, "sent")
    _, subject, text, _ = outbox.pop()
    assert subject == "HR policies: 1 link newly broken"
    assert "gone.md" in text and "missing-form.md" not in text
    assert "Still broken from before: 1" in text and "Repaired or removed since last time: 1" in text
    state = c.get(f"/api/state/{third['run_id']}").json()
    assert state["started_by"] == {"name": "HR policies", "kind": "schedule", "schedule_id": s["id"]}
    shown = c.get("/api/schedules").json()[0]
    assert shown["last"]["run_id"] == third["run_id"] and shown["running_run_id"] is None


@pytest.mark.parametrize("alert, expected", [("new", [1, 0]), ("problems", [1, 1]), ("always", [1, 1]), ("never", [0, 0])])
def test_when_to_write(site, docs, outbox, alert, expected):
    c = site()
    s = add(c, docs, alert=alert)
    counts = []
    for _ in range(2):
        run_now(site, c, s["id"])
        counts.append(len(outbox))
        outbox.clear()
    assert counts == expected


def test_always_also_writes_when_all_is_well(site, docs, outbox):
    for f in docs.rglob("*.md"):
        f.write_text("no links here", encoding="utf-8")
    s = add(site(), docs, alert="always")
    run_now(site, site(), s["id"])
    run_now(site, site(), s["id"])
    assert [m[1] for m in outbox] == ["First scan of HR policies: no broken links", "HR policies: no broken links"]


def test_a_document_that_cannot_be_read_fixes_nothing(site, docs, outbox):
    """Its links are not gone, we just cannot see them today."""
    c = site()
    word = docs / "handbook.docx"
    d = docx.Document()
    link = d.part.relate_to("gone.docx", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
                            is_external=True)
    p = d.add_paragraph("see ")._p
    h = p.makeelement(qn("w:hyperlink"), {qn("r:id"): link})
    p.append(h)
    r = h.makeelement(qn("w:r"), {})
    h.append(r)
    t = r.makeelement(qn("w:t"), {})
    t.text = "the annex"
    r.append(t)
    d.save(word)
    s = add(c, docs)
    assert run_now(site, c, s["id"])["new"] == 3
    good = word.read_bytes()
    word.write_bytes(b"half a file")
    r = run_now(site, c, s["id"])
    assert (r["status"], r["new"], r["still"], r["fixed"]) == ("ok", 0, 2, 0)
    word.write_bytes(good)
    r = run_now(site, c, s["id"])
    assert (r["new"], r["still"], r["fixed"]) == (0, 3, 0)          # still known, so no second alert


def test_unknown_is_not_fixed(site, docs):
    s = add(site(), docs)
    base = {"folder": str(docs), "counts": {}, "documents": [], "occurrences": [
        {"key": "https://a.example/x", "doc_path": "a.md", "link_type": "web"}]}
    look = lambda group: site.team.schedules.compare(s["id"], base | {"results": {"https://a.example/x": {"group": group}}})
    assert look("broken")["new"] == ["https://a.example/x"]
    assert look("unknown") == {"new": [], "still": [], "fixed": [], "first": True}
    assert look("wrong")["still"] == ["https://a.example/x"]
    assert look("ok")["fixed"] == ["https://a.example/x"]
    assert look("broken")["new"] == ["https://a.example/x"]          # it broke again


# ---------------------------------------------------------------- when things go wrong

def test_a_failing_schedule_writes_once(site, docs, outbox, tmp_path):
    c = site()
    s = add(c, docs)
    run_now(site, c, s["id"])
    outbox.clear()
    away = tmp_path / "unplugged"
    docs.rename(away)
    bad = [run_now(site, c, s["id"]) for _ in range(3)]
    assert [b["status"] for b in bad] == ["failed"] * 3 and "Folder not found" in bad[0]["error"]
    assert [m[1] for m in outbox] == ["HR policies: the scan could not run"]
    assert "Folder not found" in outbox[0][2] and ".." not in outbox[0][2]
    away.rename(docs)
    ok = run_now(site, c, s["id"])
    assert (ok["status"], ok["new"], ok["still"], ok["fixed"]) == ("ok", 0, 2, 0)     # nothing was forgotten
    docs.rename(away)
    run_now(site, c, s["id"])
    assert len(outbox) == 2                                                            # a new failure is news again


def test_an_empty_folder_is_not_good_news(site, docs, outbox, tmp_path):
    """An unmounted network drive often looks like an empty folder."""
    c = site()
    s = add(c, docs)
    run_now(site, c, s["id"])
    docs.rename(tmp_path / "unplugged")
    docs.mkdir()
    r = run_now(site, c, s["id"])
    assert r["status"] == "failed" and "No documents were found, although there were 2 documents last time" in r["error"]


def test_no_internet_is_not_a_result(site, docs, outbox, monkeypatch):
    (docs / "policy.md").write_text("[a](https://a.example.invalid/x)", encoding="utf-8")
    s = add(site(), docs)
    import pipeline.runner as runner
    from pipeline.check import CheckResult, LABELS
    monkeypatch.setattr(runner, "classify", lambda ck, key, url, ltype, *a: CheckResult(
        key, url, "OFFLINE", *LABELS["OFFLINE"], "", "") if ltype == "web" else CheckResult(key, url, "OK", *LABELS["OK"], "", ""))
    monkeypatch.setattr(runner.time, "sleep", lambda s: None)
    r = run_now(site, site(), s["id"])
    assert r["status"] == "failed" and "no internet connection" in r["error"]


def test_a_mail_server_that_is_down_is_tried_again(site, docs, outbox, monkeypatch):
    c = site()
    s = add(c, docs)
    works = type(site.team.mail).send

    def down(self, *a):
        raise Problem("There is no mail server called mail.acme.com. Check the name.", status=502)
    monkeypatch.setattr(type(site.team.mail), "send", down)
    r = run_now(site, c, s["id"])
    assert r["status"] == "ok" and r["email"].startswith("Not sent yet: There is no mail server")
    site.team.scheduler.tick()
    assert site.team.db.one("SELECT tries FROM outbox")["tries"] == 1          # not at once again
    monkeypatch.setattr(type(site.team.mail), "send", works)
    site.team.db.run("UPDATE outbox SET next_try_at=0")
    site.team.scheduler.tick()
    assert len(outbox) == 1 and c.get(f"/api/schedules/{s['id']}/history").json()[0]["email"] == "sent"
    assert site.team.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 0


def test_email_not_set_up_is_said(site, docs):
    s = add(site(), docs)
    assert run_now(site, site(), s["id"])["email"] == "Not sent: email is not set up"


def test_a_scan_cut_off_by_a_restart_is_done_again_once(site, docs, outbox):
    c = site()
    s = add(c, docs)
    schedules, sched = site.team.schedules, site.team.scheduler
    for expected_queued in (True, False):
        schedules.db.run("UPDATE schedules SET next_run_at=?", time.time() + 999)
        schedules.begin(s["id"])                       # started, then the power went out
        sched.recover()
        assert c.get(f"/api/schedules/{s['id']}/history").json()[0]["error"] == scheduler_mod.STOPPED
        assert bool(schedules.due()) is expected_queued
    assert run_now(site, c, s["id"])["status"] == "ok"
    schedules.begin(s["id"])
    assert c.get("/api/schedules").json()[0]["last"]["status"] == "ok"         # the last result, not the scan that is running
    sched.recover()
    assert schedules.due()                             # it worked in between, so try again
    sched.active = None


def test_run_now_does_not_wait_for_the_next_step(site, docs, outbox, monkeypatch):
    c = site()
    s = add(c, docs)
    monkeypatch.setattr(scheduler_mod, "TICK", 60)
    site.team.scheduler.start()
    try:
        c.post(f"/api/schedules/{s['id']}/run")
        [now] = c.get("/api/schedules").json()
        assert now["running_run_id"] or now["last"]                 # it has begun before the page asks again
        deadline = time.time() + 20
        while not outbox and time.time() < deadline:
            time.sleep(0.05)
        assert outbox and c.get(f"/api/schedules/{s['id']}/history").json()[0]["status"] == "ok"
    finally:
        site.team.scheduler.stop()
        site.team.scheduler._thread.join(5)
        site.team.scheduler._thread = None


def test_missed_runs_are_made_up_once(site, docs, outbox):
    s = add(site(), docs)
    site.team.db.run("UPDATE schedules SET next_run_at=?", time.time() - 5 * 86400)      # LinkGuard was off for days
    due = site.team.schedules.due()
    assert site.team.schedules.claim(due) and not site.team.schedules.claim(due)          # a second LinkGuard loses
    assert site.team.schedules.due() is None
    assert site.team.schedules.get(s["id"])["next_run_at"] > time.time()


def test_changes_during_a_scan(site, docs, outbox, tmp_path):
    c = site()
    s = add(c, docs)
    other = tmp_path / "IT"
    other.mkdir()
    run = type("Run", (), {"id": "r1", "done": True, "state": {"documents": [], "occurrences": [], "results": {}, "folder": ""}})()
    sched = site.team.scheduler
    for change in (lambda: c.patch(f"/api/schedules/{s['id']}", json={"source": {"type": "folder", "folder": str(other)}}),
                   lambda: c.delete(f"/api/schedules/{s['id']}")):
        sched.active = (site.team.schedules.get(s["id"]), site.team.schedules.begin(s["id"]), run, time.time())
        assert change().status_code == 200
        sched.tick()
        assert not outbox and not site.team.db.all("SELECT * FROM schedule_runs")


def test_old_reports_are_cleared_but_not_approved_fixes(site, docs, outbox, monkeypatch):
    monkeypatch.setitem(server.SETTINGS, "keep_scheduled_reports", 2)
    c = site()
    s = add(c, docs)
    ids = []
    for i in range(4):
        ids.append(run_now(site, c, s["id"])["run_id"])
        if i == 0:
            (server.RUNS / ids[0] / "applied.json").write_text("{}")
    assert [(server.RUNS / i).exists() for i in ids] == [True, False, True, True]
    assert [h["run_id"] for h in c.get(f"/api/schedules/{s['id']}/history").json()] == [ids[3], ids[2], "", ids[0]]


# ---------------------------------------------------------------- who may do what

def test_reviewers_schedule_only_folders_an_admin_allowed(site, docs, monkeypatch, tmp_path):
    admin = site.admin()
    ravi, viewer = site.person(admin, "reviewer"), site.person(admin, "viewer")
    body = {"name": "HR", "source": {"type": "folder", "folder": str(docs)}, "recipients": "it@acme.com, hr@acme.com", **DAILY}
    r = ravi.post("/api/schedules", json=body)
    assert r.status_code == 403 and r.json()["field"] == "folder"
    monkeypatch.setitem(server.SETTINGS, "allowed_roots", [str(docs)])
    s = ravi.post("/api/schedules", json=body).json()
    assert s["recipients"] == ["it@acme.com", "hr@acme.com"] and s["created_by"] == "Reviewer"
    r = ravi.patch(f"/api/schedules/{s['id']}", json={"source": {"type": "folder", "folder": str(tmp_path)}})
    assert r.status_code == 403
    assert viewer.get("/api/schedules").json()[0]["id"] == s["id"]
    for call in (viewer.post("/api/schedules", json=body), viewer.patch(f"/api/schedules/{s['id']}", json={"name": "x"}),
                 viewer.delete(f"/api/schedules/{s['id']}"), viewer.post(f"/api/schedules/{s['id']}/run")):
        assert call.status_code == 403


def test_form_mistakes(site, docs, monkeypatch):
    c = site()
    ok = {"name": "HR", "source": {"type": "folder", "folder": str(docs)}, "recipients": ["it@acme.com"], **DAILY}
    for change, field in (({"name": " "}, "name"), ({"recipients": []}, "recipients"), ({"recipients": ["nope"]}, "recipients"),
                          ({"source": {"type": "folder", "folder": str(docs / "no")}}, "folder"), ({"source": None}, "source"),
                          ({"alert": "sometimes"}, "alert"), ({"time": "8am"}, "time")):
        r = c.post("/api/schedules", json=ok | change)
        assert r.status_code == 400 and r.json()["field"] == field, (change, r.text)
    assert c.post("/api/schedules", json=ok | {"recipients": [], "alert": "never"}).status_code == 200
    monkeypatch.setitem(server.SETTINGS, "private", True)            # the company rule counts when nothing is said
    assert c.post("/api/schedules", json=ok).json()["private"] is True


def test_switching_off_and_on(site, docs):
    c = site()
    s = add(c, docs)
    off = c.patch(f"/api/schedules/{s['id']}", json={"enabled": False}).json()
    assert off["next_run_at"] == "" and off["enabled"] is False and off["recipients"] == ["it@acme.com"]
    on = c.patch(f"/api/schedules/{s['id']}", json={"enabled": True, "time": "9:30"}).json()
    assert on["next_run_at"] and on["when"] == "Every day at 09:30"
    p = c.post("/api/schedules/preview", json=DAILY | {"repeat": "weekly", "weekdays": [4]}).json()
    assert p["when"] == "Every Friday at 08:00" and len(set(p["next"])) == 3


def test_a_daily_scan_does_not_believe_yesterdays_answers(site, docs):
    """linkdb reuses answers for 24 hours; a scan at 08:00 every day would find yesterday's just young enough."""
    db = server.get_linkdb()
    db.put_check("https://a.example/x", {"key": "https://a.example/x", "label": "OK"})
    db.put_remedy("https://a.example/x", "HARD_BROKEN", [{"url": "https://a.example/y"}])
    db._db.execute("UPDATE checks SET checked_at=checked_at-86000")
    db._db.execute("UPDATE remedies SET found_at=found_at-3*86400")
    assert db.get_check("https://a.example/x") is not None
    seen = {}
    real = server.launch_scan
    server.launch_scan = lambda *a, **k: seen.update(k)
    try:
        server.launch_scheduled({"id": 1, "name": "x", "private": False, "source": {"type": "folder", "folder": str(docs)}})
    finally:
        server.launch_scan = real
    assert db.get_check("https://a.example/x", seen["check_age"]) is None
    assert db.get_remedy("https://a.example/x", "HARD_BROKEN") is None
    assert db.get_remedy("https://a.example/x", "HARD_BROKEN", seen["remedy_age"])
    assert seen["second_look"] == 600
