"""The background worker: starts scans when they are due, works out what is new, and sends the emails.

One thread, one scheduled scan at a time, because a scan already uses the whole computer. `tick` does one small step and
never waits for a scan, so a slow scan does not hold up emails, and a test can call it directly.
"""
from __future__ import annotations

import json
import shutil
import threading
import time
import traceback

from .common import Problem, plural
from .mail import alert_message, failure_message, spell_time
from .schedules import Schedules, in_words, zone

TICK = 10                          # seconds between two steps while nothing is running
LONGEST_SCAN = 24 * 3600
KEEP_REPORTS = 60                  # per schedule; older ones are deleted, except where fixes were approved
RETRY = (60, 300, 1800, 7200, 21600, 43200)      # an email that could not be sent is tried again after these seconds
STOPPED = "LinkGuard was closed while this scan was running."


class Scheduler:
    def __init__(self, team, launch):
        """launch(schedule) starts the scan and returns its Run; it raises Problem when that is not possible."""
        self.team, self.launch = team, launch
        self.active: tuple | None = None        # (schedule, id in schedule_runs, Run, when it started)
        self._thread: threading.Thread | None = None
        self._stopped = False
        self._wake, self._looked = threading.Event(), threading.Event()

    @property
    def schedules(self) -> Schedules:
        return self.team.schedules

    def start(self):
        self.recover()
        self._stopped = False
        self._thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
        self._thread.start()

    def stop(self):
        self._stopped = True
        self._wake.set()

    def look_now(self):
        """After "Run now": start what is due at once, and come back when that has happened."""
        if self._thread:
            self._looked.clear()
            self._wake.set()
            self._looked.wait(3)

    def _loop(self):
        while True:
            self._wake.wait(1 if self.active else TICK)
            self._wake.clear()
            if self._stopped:
                return
            try:
                self.tick()
            except Exception:                   # a bug here must not end scheduled scans for good
                traceback.print_exc()

    def recover(self):
        """After a restart, a scan that was running is gone. Do it again, unless that already happened twice in a row
        (then the scan itself may be what stops LinkGuard)."""
        for r in self.team.db.all("SELECT * FROM schedule_runs WHERE status='running'"):
            good = self.schedules.last_good(r["schedule_id"], r["id"])
            stopped_before = [f for f in self.schedules.failures_since(r["schedule_id"], good, r["id"])
                              if f["error"] == STOPPED]
            self.schedules.finish(r["id"], "failed", error=STOPPED)
            if not stopped_before:
                self.schedules.run_soon(r["schedule_id"])

    def tick(self):
        if self.active:
            s, row, run, started = self.active
            if run.done:
                self.active = None
                self._finished(s, row, run)
            elif time.time() - started > LONGEST_SCAN:
                self.active = None
                self._failed(s, row, "The scan was still not finished after 24 hours.")
        if not self.active:
            s = self.schedules.due()
            if s and self.schedules.claim(s):
                self._begin(s)
        self._looked.set()
        self._send_waiting()

    # ------------------------------------------------------------ one scan
    def _begin(self, s: dict):
        row = self.schedules.begin(s["id"])
        try:
            run = self.launch(s)
        except Exception as e:
            if not isinstance(e, Problem):
                traceback.print_exc()
            return self._failed(s, row, sentence(e.detail if isinstance(e, Problem) else f"{type(e).__name__}: {e}"))
        self.schedules.note(row, run_id=run.id)
        self.active = (s, row, run, time.time())

    def _finished(self, was: dict, row: int, run):
        try:
            s = self.schedules.get(was["id"])
        except Problem:
            return                              # deleted during the scan
        if s["source"] != was["source"]:        # now about another folder: this result says nothing about that one
            self.team.db.run("DELETE FROM schedule_runs WHERE id=?", row)
            return
        state = run.state
        error = sentence(state["error"]) if state.get("error") else self._doubtful(s, row, state)
        if error:
            return self._failed(s, row, error)
        with self.team.db.tx():                 # all or nothing: a link remembered as "known" has also been reported
            diff = self.schedules.compare(s["id"], state)
            self.schedules.finish(row, "ok", documents=len(state["documents"]),
                                  **{k: len(diff[k]) for k in ("new", "still", "fixed")})
            if {"new": diff["new"], "problems": diff["new"] or diff["still"], "always": True}.get(s["alert"]):
                url = self.team.public_url()
                self._to_send(s, row, alert_message(s, in_words(s), state, diff, self._started(s, row),
                                                    f"{url}/?run={run.id}" if url else ""))
        self._tidy(s["id"])

    def _doubtful(self, s: dict, row: int, state: dict) -> str:
        """Why a scan that did finish must not be believed, or ""."""
        good = self.schedules.last_good(s["id"], row)
        if good and good["documents"] and not state["documents"]:
            return (f"No documents were found, although there {'was' if good['documents'] == 1 else 'were'} "
                    f"{plural(good['documents'], 'document')} last time. Is the folder still connected?")
        web = {o["key"] for o in state["occurrences"] if o["link_type"] == "web"}
        if web and all(state["results"][k]["label"] == "OFFLINE" for k in web):
            return "There was no internet connection, so no link could be checked."
        return ""

    def _failed(self, s: dict, row: int, error: str):
        """Note it, and send one email when it starts going wrong, not one after every try."""
        good = self.schedules.last_good(s["id"], row)
        told = [f for f in self.schedules.failures_since(s["id"], good, row) if f["error"] != STOPPED]
        with self.team.db.tx():
            self.schedules.finish(row, "failed", error=error)
            if s["alert"] != "never" and not told:
                self._to_send(s, row, failure_message(s, in_words(s), error, self._started(s, row), self.team.public_url()))

    def _started(self, s: dict, row: int) -> str:
        t = self.team.db.one("SELECT started_at FROM schedule_runs WHERE id=?", row)["started_at"]
        return spell_time(t, zone(s["timezone"]))

    def _tidy(self, schedule_id: int):
        keep = int(self.team.settings.get("keep_scheduled_reports") or KEEP_REPORTS)
        for r in self.team.db.all("SELECT id, run_id FROM schedule_runs WHERE schedule_id=? AND run_id<>'' "
                                  "AND status<>'running' ORDER BY id DESC LIMIT -1 OFFSET ?", schedule_id, keep):
            folder = self.team.work / "runs" / r["run_id"]
            if (folder / "applied.json").exists():
                continue                        # approved fixes, and the backup that undo needs
            shutil.rmtree(folder, ignore_errors=True)
            self.schedules.note(r["id"], run_id="")

    # ------------------------------------------------------------ emails
    def _to_send(self, s: dict, row: int, message: tuple[str, str, str]):
        if not self.team.mail.ready():
            return self.schedules.note(row, email="Not sent: email is not set up")
        self.team.db.run("INSERT INTO outbox(schedule_run_id, recipients, subject, text, html, next_try_at) "
                         "VALUES (?,?,?,?,?,0)", row, json.dumps(s["recipients"]), *message)
        self.schedules.note(row, email="Waiting to be sent")

    def _send_waiting(self):
        for m in self.team.db.all("SELECT * FROM outbox WHERE next_try_at<=? ORDER BY id LIMIT 5", time.time()):
            try:
                result = self.team.mail.send(json.loads(m["recipients"]), m["subject"], m["text"], m["html"]) or "sent"
            except Problem as e:
                if m["tries"] < len(RETRY):
                    self.team.db.run("UPDATE outbox SET tries=tries+1, next_try_at=? WHERE id=?",
                                     time.time() + RETRY[m["tries"]], m["id"])
                    self.schedules.note(m["schedule_run_id"], email=f"Not sent yet: {e.detail}")
                    continue
                result = f"Not sent: {e.detail}"
            with self.team.db.tx():
                self.team.db.run("DELETE FROM outbox WHERE id=?", m["id"])
                self.schedules.note(m["schedule_run_id"], email=result)


def sentence(text: str) -> str:
    """With a full stop, because more text follows it in an email."""
    text = str(text).strip()
    return text if text.endswith((".", "!", "?")) else text + "."
