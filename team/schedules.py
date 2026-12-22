"""When a scan runs, and what is new compared with its previous run."""
from __future__ import annotations

import calendar
import datetime as dt
import json
import re
import time
from zoneinfo import ZoneInfo

from .common import Problem, as_bool, clean_email, clean_text, iso
from .store import Store

REPEATS = ("hourly", "daily", "weekly", "monthly")
ALERTS = ("new", "problems", "always", "never")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MAX_RECIPIENTS = 50

# ---------------------------------------------------------------- times

def zone(name) -> ZoneInfo:
    try:
        return ZoneInfo(str(name or ""))
    except Exception:                    # not found, or not even shaped like a time zone name
        raise Problem(f"'{name}' is not a time zone. Use a name such as Asia/Kolkata.", field="timezone")


def last_day(d: dt.date) -> int:
    return calendar.monthrange(d.year, d.month)[1]


def next_run(s: dict, after: float) -> float:
    """The first moment later than `after` (seconds since 1970) at which this schedule is due.
    Times are wall-clock times in the schedule's own zone, so 08:00 stays 08:00 when the clocks change."""
    tz = zone(s["timezone"])
    hour, minute = (int(x) for x in s["time"].split(":"))
    now = dt.datetime.fromtimestamp(after, tz)
    if s["repeat"] == "hourly":
        t = now.replace(minute=minute, second=0, microsecond=0).timestamp()
        while t <= after:
            t += 3600
        return t
    day = now.date()
    for _ in range(63):                  # the longest gap is a month
        due = (s["repeat"] == "daily"
               or s["repeat"] == "weekly" and day.weekday() in s["weekdays"]
               or s["repeat"] == "monthly" and day.day == min(s["month_day"], last_day(day)))
        if due:
            t = dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz).timestamp()
            if t > after:
                return t
        day += dt.timedelta(days=1)
    raise Problem("This schedule never runs", field="repeat")


def in_words(s: dict) -> str:
    """"Every Monday and Thursday at 08:00"."""
    if s["repeat"] == "hourly":
        m = int(s["time"].split(":")[1])
        return "Every hour, on the hour" if m == 0 else f"Every hour at {m} minutes past"
    if s["repeat"] == "daily" or (s["repeat"] == "weekly" and len(s["weekdays"]) == 7):
        when = "Every day"
    elif s["repeat"] == "weekly":
        days = [DAYS[d] for d in s["weekdays"]]
        when = "Every weekday" if s["weekdays"] == [0, 1, 2, 3, 4] else \
            "Every " + (", ".join(days[:-1]) + " and " + days[-1] if len(days) > 1 else days[0])
    elif s["month_day"] >= 31:
        when = "On the last day of every month"
    else:
        n = s["month_day"]
        th = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
        when = f"On the {n}{th} of every month"
    return f"{when} at {s['time']}"


def clean_timing(body: dict, old: dict | None = None) -> dict:
    """The when-part of a schedule, checked. `old` fills in what the browser did not send."""
    get = lambda k, default: body[k] if body.get(k) is not None else (old or {}).get(k, default)
    s = {"repeat": str(get("repeat", "weekly")), "time": str(get("time", "08:00")).strip(),
         "weekdays": get("weekdays", [0]), "month_day": get("month_day", 1),
         "timezone": str(get("timezone", "UTC")).strip()}
    if s["repeat"] not in REPEATS:
        raise Problem("Choose hourly, daily, weekly or monthly", field="repeat")
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s["time"])
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise Problem("Enter the time like 08:00", field="time")
    s["time"] = f"{int(m[1]):02d}:{m[2]}"
    try:
        s["weekdays"] = sorted({int(d) for d in s["weekdays"]})
        s["month_day"] = int(s["month_day"])
    except (TypeError, ValueError):
        raise Problem("Choose the days", field="weekdays")
    if any(d not in range(7) for d in s["weekdays"]) or (s["repeat"] == "weekly" and not s["weekdays"]):
        raise Problem("Choose at least one day of the week", field="weekdays")
    if not 1 <= s["month_day"] <= 31:
        raise Problem("Choose a day from 1 to 31", field="month_day")
    zone(s["timezone"])
    return s


# ---------------------------------------------------------------- the list of schedules

class Schedules:
    def __init__(self, store: Store):
        self.db = store

    @staticmethod
    def _row(r: dict) -> dict:
        return dict(r, enabled=bool(r["enabled"]), private=bool(r["private"]), source=json.loads(r["source"]),
                    weekdays=json.loads(r["weekdays"]), recipients=json.loads(r["recipients"]))

    def get(self, schedule_id: int) -> dict:
        r = self.db.one("SELECT * FROM schedules WHERE id=?", schedule_id)
        if not r:
            raise Problem("That schedule is not there any more", status=404)
        return self._row(r)

    def list(self) -> list[dict]:
        return [self._row(r) for r in self.db.all("SELECT * FROM schedules ORDER BY name COLLATE NOCASE, id")]

    def save(self, body: dict, source: dict, by: str, schedule_id: int = 0) -> dict:
        """Create (schedule_id 0) or change a schedule. `source` has been checked by the caller."""
        old = self.get(schedule_id) if schedule_id else {}
        s = clean_timing(body, old)
        s["name"] = clean_text(body.get("name", old.get("name")), "name", "a name")
        s["alert"] = str(body.get("alert") or old.get("alert") or "new")
        if s["alert"] not in ALERTS:
            raise Problem("Choose when to send an email", field="alert")
        to = body.get("recipients", old.get("recipients") or [])
        if isinstance(to, str):
            to = [x for x in re.split(r"[\s,;]+", to) if x]
        s["recipients"] = list(dict.fromkeys(clean_email(x, "recipients") for x in to))
        if len(s["recipients"]) > MAX_RECIPIENTS:
            raise Problem(f"At most {MAX_RECIPIENTS} email addresses", field="recipients")
        if s["alert"] != "never" and not s["recipients"]:
            raise Problem("Add an email address, or choose not to send emails", field="recipients")
        s["enabled"] = as_bool(body.get("enabled", old.get("enabled", True)))
        s["private"] = as_bool(body.get("private", old.get("private", False)))
        due = next_run(s, time.time()) if s["enabled"] else None
        values = (s["name"], int(s["enabled"]), json.dumps(source), s["repeat"], s["time"], json.dumps(s["weekdays"]),
                  s["month_day"], s["timezone"], int(s["private"]), s["alert"], json.dumps(s["recipients"]), due)
        with self.db.tx():
            if schedule_id:
                self.db.run("UPDATE schedules SET name=?, enabled=?, source=?, repeat=?, time=?, weekdays=?, month_day=?, "
                            "timezone=?, private=?, alert=?, recipients=?, next_run_at=? WHERE id=?", *values, schedule_id)
                if source != old["source"]:       # another folder: nothing is known about its links yet
                    self.db.run("DELETE FROM schedule_links WHERE schedule_id=?", schedule_id)
            else:
                schedule_id = self.db.run(
                    "INSERT INTO schedules(name, enabled, source, repeat, time, weekdays, month_day, timezone, private, "
                    "alert, recipients, next_run_at, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    *values, by, time.time()).lastrowid
        return self.get(schedule_id)

    def remove(self, schedule_id: int):
        self.get(schedule_id)
        self.db.run("DELETE FROM schedules WHERE id=?", schedule_id)      # its history goes with it, the scans stay

    def run_soon(self, schedule_id: int):
        self.get(schedule_id)
        if self.running(schedule_id):
            raise Problem("This scan is running already", status=409)
        self.db.run("UPDATE schedules SET next_run_at=? WHERE id=?", time.time(), schedule_id)

    def due(self) -> dict | None:
        r = self.db.one("SELECT * FROM schedules WHERE next_run_at<=? ORDER BY next_run_at LIMIT 1", time.time())
        return self._row(r) if r else None

    def claim(self, s: dict) -> bool:
        """Take a due schedule and set its next time, before the scan starts: whatever happens during the scan (or in
        a second LinkGuard on the same workspace), it is not started twice."""
        return self.db.run("UPDATE schedules SET next_run_at=? WHERE id=? AND next_run_at=?",
                           next_run(s, time.time()) if s["enabled"] else None, s["id"], s["next_run_at"]).rowcount == 1

    # ------------------------------------------------------------ runs
    def running(self, schedule_id: int) -> dict | None:
        return self.db.one("SELECT * FROM schedule_runs WHERE schedule_id=? AND status='running'", schedule_id)

    def begin(self, schedule_id: int) -> int:
        return self.db.run("INSERT INTO schedule_runs(schedule_id, started_at, status) VALUES (?,?,'running')",
                           schedule_id, time.time()).lastrowid

    def note(self, row_id: int, **values):
        """Change columns of one run."""
        self.db.run(f"UPDATE schedule_runs SET {', '.join(k + '=?' for k in values)} WHERE id=?", *values.values(), row_id)

    def finish(self, row_id: int, status: str, **values):
        self.note(row_id, status=status, finished_at=time.time(), **values)

    def last_good(self, schedule_id: int, before: int) -> dict | None:
        """The last run that worked, before the run with this row id."""
        return self.db.one("SELECT * FROM schedule_runs WHERE schedule_id=? AND id<? AND status='ok' "
                           "ORDER BY id DESC LIMIT 1", schedule_id, before)

    def failures_since(self, schedule_id: int, good: dict | None, before: int) -> list[dict]:
        return self.db.all("SELECT * FROM schedule_runs WHERE schedule_id=? AND id>? AND id<? AND status='failed' ORDER BY id",
                           schedule_id, good["id"] if good else 0, before)

    def history(self, schedule_id: int, limit: int = 50) -> list[dict]:
        return [self.public_run(r) for r in self.db.all(
            "SELECT * FROM schedule_runs WHERE schedule_id=? ORDER BY id DESC LIMIT ?", schedule_id, limit)]

    @staticmethod
    def public_run(r: dict) -> dict:
        return {"run_id": r["run_id"], "at": iso(r["started_at"]), "finished_at": iso(r["finished_at"]),
                "status": r["status"], "error": r["error"], "new": r["new"], "still": r["still"], "fixed": r["fixed"],
                "email": r["email"]}

    def public(self, s: dict) -> dict:
        newest = self.db.all("SELECT * FROM schedule_runs WHERE schedule_id=? ORDER BY id DESC LIMIT 2", s["id"])
        running = next((r for r in newest if r["status"] == "running"), None)
        last = next((r for r in newest if r["status"] != "running"), None)      # the last one with a result
        return {k: s[k] for k in ("id", "name", "enabled", "source", "repeat", "time", "weekdays", "month_day",
                                  "timezone", "private", "alert", "recipients", "created_by")} | {
            "when": in_words(s), "next_run_at": iso(s["next_run_at"]),
            "running_run_id": running["run_id"] or None if running else None,
            "last": self.public_run(last) if last else None}

    # ------------------------------------------------------------ what is new
    def compare(self, schedule_id: int, state: dict) -> dict:
        """Compare a finished scan with what this schedule already knew, and remember the result.

        {"first": bool, "new": [key], "still": [key], "fixed": [key]}. Broken means the groups "broken" and "wrong".
        A known link is only called fixed when this scan really saw that: it works now, or it is gone from documents
        that could be read. If it could not be checked, or its document was open in Word, it stays known."""
        known = {r["key"]: r for r in self.db.all("SELECT * FROM schedule_links WHERE schedule_id=?", schedule_id)}
        results = state["results"]
        bad = [k for k, r in results.items() if r["group"] in ("broken", "wrong")]
        places: dict[str, list[str]] = {}
        for o in state["occurrences"]:
            seen = places.setdefault(o["key"], [])
            if o["doc_path"] not in seen:
                seen.append(o["doc_path"])
        unreadable = {d["path"] for d in state["documents"] if d.get("status", "ok") != "ok"}

        fixed = []
        for k, row in known.items():
            r = results.get(k)
            if r is None:
                if not unreadable.intersection(json.loads(row["places"])):
                    fixed.append(k)
            elif r["group"] == "ok":
                fixed.append(k)
        bad.sort(key=lambda k: -state["counts"].get(k, 0))          # the most used ones first
        diff = {"new": [k for k in bad if k not in known], "still": [k for k in bad if k in known], "fixed": fixed,
                "first": self.db.one("SELECT 1 AS x FROM schedule_runs WHERE schedule_id=? AND status='ok' LIMIT 1",
                                     schedule_id) is None}
        now = time.time()
        with self.db.tx():
            for k in bad:
                self.db.run("INSERT INTO schedule_links(schedule_id, key, since, places) VALUES (?,?,?,?) "
                            "ON CONFLICT(schedule_id, key) DO UPDATE SET places=excluded.places",
                            schedule_id, k, now, json.dumps(places.get(k, [])[:200]))
            for k in fixed:
                self.db.run("DELETE FROM schedule_links WHERE schedule_id=? AND key=?", schedule_id, k)
        return diff
