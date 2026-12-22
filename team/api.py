"""The HTTP routes of the team features, and the object that ties them together."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Body, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .access import COOKIE, Gate, Identity
from .accounts import LINK_HOURS, SESSION_DAYS, Accounts, new_setup_code
from .common import Problem, as_bool, clean_email, iso, plural
from .connections import Connections
from .mail import Mail, clean_public_url, link_message, test_message
from .scheduler import Scheduler
from .schedules import Schedules, clean_timing, in_words, next_run
from .store import Store
from .vault import Vault


class Team:
    """Everything the team features need, made once by server.py."""

    def __init__(self, work: Path, settings: dict, shared: bool):
        self.work, self.settings, self.shared = Path(work), settings, shared
        self._store: Store | None = None
        self._lock = threading.RLock()
        self._code = ""
        self.gate = Gate(self)
        self.mail = Mail(self)
        self.check_folder = lambda folder, who=None: None      # set by install

    # opened on first use, so that importing server.py creates no files
    @property
    def db(self) -> Store:
        with self._lock:
            if self._store is None:
                self._store = Store(self.work / "team.db")
                self._vault = Vault(self.work)
            return self._store

    @property
    def vault(self) -> Vault:
        self.db
        return self._vault

    @property
    def accounts(self) -> Accounts:
        return Accounts(self.db, float(self.settings.get("session_hours") or 12))

    @property
    def schedules(self) -> Schedules:
        return Schedules(self.db)

    @property
    def connections(self) -> Connections:
        return Connections(self)

    def setup_code(self) -> str:
        """The code that lets someone create the first admin on a server that has no accounts yet."""
        with self._lock:
            if not self._code:
                self._code = new_setup_code()
            return self._code

    def public_url(self) -> str:
        """Address people use to open LinkGuard, for links in emails: from the email form, else from settings.json."""
        return self.db.get_setting("public_url") or str(self.settings.get("public_url") or "").rstrip("/")

    def set_public_url(self, value):
        self.db.set_setting("public_url", clean_public_url(value))

    def welcome(self, port: int, https: bool = False) -> str:
        """What the console says when the server starts."""
        if not self.shared and not self.gate.login_required():
            return f"LinkGuard is running at http://localhost:{port}  (close this window to stop it)"
        lines = [f"LinkGuard is running for your team on port {port}."]
        if not self.accounts.any():
            lines += ["", "  There are no accounts yet. Open LinkGuard in a browser and create the first admin account",
                      f"  with this setup code:   {self.setup_code()}", ""]
        if self.shared and not https and not self.public_url().startswith("https://"):
            lines += ["WARNING: passwords travel unencrypted over plain http. Set https_cert and https_key in "
                      "settings.json,", "or put LinkGuard behind an https proxy and set public_url."]
        return "\n".join(lines)

    def install(self, app: FastAPI, check_folder, launch):
        """check_folder(path, who) raises when that person may not scan that folder; launch(schedule) starts a scan."""
        self.check_folder = check_folder
        self.scheduler = Scheduler(self, launch)
        app.middleware("http")(self.gate)
        app.add_exception_handler(Problem, _problem)
        app.add_exception_handler(RequestValidationError, _not_understood)
        for routes in (account_routes, email_routes, connection_routes, schedule_routes):
            app.include_router(routes(self))

    def send_link(self, u: dict, token: str, invited_by: str = ""):
        """Email someone their invite or new-password link. The address in it is the one an admin entered, never the
        one in the request: that could be forged, and would send the token to somebody else."""
        purpose = "reset" if u["password"] else "invite"
        hours = LINK_HOURS[purpose]
        self.mail.send([u["email"]], *link_message(purpose, u["name"], f"{self.public_url()}/?invite={token}",
                                                   f"{hours // 24} days" if hours > 48 else f"{hours} hours", invited_by))


def _problem(request: Request, e: Problem) -> JSONResponse:
    return JSONResponse(e.to_dict(), status_code=e.status,
                        headers={"Retry-After": str(e.retry_after)} if e.retry_after else None)


def _not_understood(request: Request, e: RequestValidationError) -> JSONResponse:
    first = (e.errors() or [{}])[0]
    where = str((first.get("loc") or [""])[-1])
    return JSONResponse({"detail": f"The request was not understood ({where}: {first.get('msg', 'wrong shape')})"},
                        status_code=422)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


# ---------------------------------------------------------------- sign-in and people

def account_routes(team: Team) -> APIRouter:
    r = APIRouter(prefix="/api")
    gate = team.gate

    def session_of(who: Identity | None) -> dict:
        login = gate.login_required()
        return {"login_required": login,
                "setup_needed": login and not team.accounts.any(),
                "user": {"id": who.user_id, "name": who.name, "email": who.email, "role": who.role} if who else None,
                "can": (who or Identity("", "")).can(),
                "email_ready": team.mail.can_link(),       # for "Forgot password?" and invites
                "can_email": team.mail.ready()}            # for the alerts of schedules

    def signed_in(request: Request, response: Response, u: dict) -> dict:
        """Start a session for this person: set the cookie and answer like /api/session."""
        old = request.cookies.get(COOKIE)
        if old:
            team.accounts.sign_out(old)
        response.set_cookie(COOKIE, team.accounts.start_session(u["id"]), max_age=SESSION_DAYS * 86400, path="/",
                            httponly=True, samesite="strict", secure=request.url.scheme == "https")
        who = Identity(name=u["name"], role=u["role"], email=u["email"], user_id=u["id"])
        return session_of(who)

    @r.get("/session")
    def session(request: Request):
        return session_of(request.state.who)

    @r.post("/login")
    def login(request: Request, response: Response, body: dict = Body(...)):
        ip = client_ip(request)
        try:
            u = team.accounts.sign_in(body.get("email"), body.get("password"), ip)
        except Problem as e:
            if e.status == 401:
                team.db.log("Not signed in", "login.failed",
                            f"Wrong email or password for {str(body.get('email') or '')[:100]!r} from {ip}")
            raise
        out = signed_in(request, response, u)
        team.db.log(_who(u), "login", "Signed in")
        return out

    @r.post("/logout")
    def logout(request: Request, response: Response):
        team.accounts.sign_out(request.cookies.get(COOKIE, ""))
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")
        return {"ok": True}

    @r.post("/first-admin")
    def first_admin(request: Request, response: Response, body: dict = Body(...)):
        if team.accounts.any():
            raise Problem("There is already an account here. Sign in instead.", status=409)
        if gate.login_required():         # a server others can reach: only someone who can see its console
            team.accounts.check_code(body.get("code"), team.setup_code(), client_ip(request))
        u = team.accounts.create_first_admin(body.get("name"), body.get("email"), body.get("password"))
        team.db.log(_who(u), "user.first_admin", f"Created the first admin account ({u['email']})")
        return signed_in(request, response, u)

    @r.get("/invite/{token}")
    def invite(token: str):
        x = team.accounts.open_link(token)
        return {"name": x["name"], "email": x["email"], "purpose": x["purpose"]}

    @r.post("/invite/{token}")
    def use_invite(token: str, request: Request, response: Response, body: dict = Body(...)):
        u = team.accounts.use_link(token, body.get("password"))
        team.db.log(_who(u), f"user.{u['purpose']}_used",
                    "Joined LinkGuard" if u["purpose"] == "invite" else "Chose a new password")
        return signed_in(request, response, u)

    @r.post("/forgot-password")
    def forgot_password(request: Request, body: dict = Body(...)):
        if not team.mail.can_link():
            raise Problem("LinkGuard can't send email here. Ask an admin for a link to choose a new password.", status=409)
        email, ip = clean_email(body.get("email")), client_ip(request)
        team.accounts.check_rate("forgot", email, ip)
        team.accounts.note_attempt("forgot", email, ip)
        # in the background: neither the answer nor how long it takes tells whether this person has an account
        threading.Thread(target=send_reset, args=(email,), daemon=True).start()
        return {"ok": True}

    def send_reset(email: str):
        u = team.accounts.by_email(email)
        if not u or u["disabled"]:
            return
        try:
            team.send_link(u, team.accounts.new_link(u["id"])[0])
            team.db.log(_who(u), "user.forgot", "Asked for a new password by email")
        except Problem as e:
            team.db.log("LinkGuard", "email.failed", f"Could not email {u['name']} a link for a new password: {e.detail}")

    @r.patch("/me")
    def rename_me(request: Request, body: dict = Body(...)):
        me = _account_id(request)
        return {"user": team.accounts.public(team.accounts.update(me, name=body.get("name") or ""), me)}

    @r.post("/me/password")
    def my_password(request: Request, body: dict = Body(...)):
        me = _account_id(request)
        team.accounts.change_password(me, body.get("current"), body.get("new"), client_ip(request),
                                      keep=request.cookies.get(COOKIE, ""))
        team.db.log(request.state.who, "user.password", "Changed their password")
        return {"ok": True}

    # ------------------------------------------------------------ people (admin)
    def link_answer(request: Request, u: dict, token: str, until: float) -> dict:
        """The link goes out by email when that works, and is in the answer either way."""
        emailed, error = False, ""
        if team.mail.can_link():
            try:
                team.send_link(u, token, invited_by=request.state.who.name)
                emailed = True
            except Problem as e:
                error = e.detail
        return {"user": team.accounts.public(u, request.state.who.user_id), "link": f"/?invite={token}",
                "emailed": emailed, "email_error": error, "expires_at": iso(until)}

    @r.get("/users")
    def users(request: Request):
        return [team.accounts.public(u, request.state.who.user_id) for u in team.accounts.list()]

    @r.post("/users")
    def add_user(request: Request, body: dict = Body(...)):
        if not team.accounts.any():
            raise Problem("Create your own admin account first, then invite others", status=409)
        u, token, until = team.accounts.add(body.get("name"), body.get("email"), body.get("role"))
        team.db.log(request.state.who, "user.invited", f"Invited {u['name']} ({u['email']}) as {u['role']}")
        return link_answer(request, u, token, until)

    @r.patch("/users/{user_id}")
    def change_user(user_id: int, request: Request, body: dict = Body(...)):
        before = team.accounts.get(user_id)
        off = as_bool(body["disabled"]) if "disabled" in body else None
        u = team.accounts.update(user_id, name=body.get("name"), role=body.get("role"), disabled=off)
        if u["role"] != before["role"]:
            team.db.log(request.state.who, "user.role", f"Changed {u['name']} from {before['role']} to {u['role']}")
        if u["disabled"] != before["disabled"]:
            team.db.log(request.state.who, "user.disabled" if u["disabled"] else "user.enabled",
                        f"Switched {'off' if u['disabled'] else 'on'} {u['name']}'s account")
        return {"user": team.accounts.public(u, request.state.who.user_id)}

    @r.post("/users/{user_id}/link")
    def user_link(user_id: int, request: Request):
        token, until = team.accounts.new_link(user_id)
        u = team.accounts.get(user_id)
        team.db.log(request.state.who, "user.link",
                    f"Made a {'password reset' if u['password'] else 'new invite'} link for {u['name']}")
        return link_answer(request, u, token, until)

    @r.delete("/users/{user_id}")
    def remove_user(user_id: int, request: Request):
        u = team.accounts.get(user_id)
        team.accounts.remove(user_id)
        team.db.log(request.state.who, "user.removed", f"Removed {u['name']} ({u['email']})")
        return {"ok": True}

    @r.get("/activity")
    def activity(limit: int = 50, before: int = 0):
        return [dict(a, at=iso(a["at"])) for a in team.db.activity(limit, before)]

    return r


# ---------------------------------------------------------------- email settings (admin)

def email_routes(team: Team) -> APIRouter:
    r = APIRouter(prefix="/api/email")

    @r.get("")
    def show():
        return team.mail.public()

    @r.put("")
    def save(request: Request, body: dict = Body(...)):
        out = team.mail.save(body)
        team.db.log(request.state.who, "email.changed", f"Changed how email is sent (from {out['from']})")
        return out

    @r.delete("")
    def clear(request: Request):
        team.mail.clear()
        team.db.log(request.state.who, "email.changed", "Switched email off")
        return {"ok": True}

    @r.post("/test")
    def send_test(request: Request, body: dict = Body(...)):
        to = clean_email(body.get("to") or request.state.who.email, "to")
        note = team.mail.send([to], *test_message(team.public_url()))
        return {"ok": True, "note": note}

    return r


# ---------------------------------------------------------------- SharePoint and Google Drive (admin)

def connection_routes(team: Team) -> APIRouter:
    r = APIRouter(prefix="/api/connections")

    def may_write(c: dict) -> str:
        return "it may save fixes there" if c["allow_write"] else "read only"

    @r.get("")
    def show_all(request: Request):
        return [team.connections.public(c, with_settings=request.state.who.may("manage")) for c in team.connections.list()]

    @r.post("")
    def add(request: Request, body: dict = Body(...)):
        c = team.connections.save(body)
        team.db.log(request.state.who, "connection.added",
                    f"Connected {c['settings']['place']} as {c['name']} ({may_write(c)})")
        return team.connections.public(c, with_settings=True)

    @r.post("/test")
    def test(body: dict = Body(...)):
        return team.connections.test(body)

    @r.patch("/{connection_id}")
    def change(connection_id: int, request: Request, body: dict = Body(...)):
        c = team.connections.save(body, connection_id)
        team.db.log(request.state.who, "connection.changed", f"Changed the connection {c['name']} ({may_write(c)})")
        return team.connections.public(c, with_settings=True)

    @r.delete("/{connection_id}")
    def remove(connection_id: int, request: Request):
        c = team.connections.get(connection_id)
        team.connections.remove(connection_id)
        team.db.log(request.state.who, "connection.removed",
                    f"Removed the connection {c['name']} and LinkGuard's copy of {plural(c['files'], 'document')}")
        return {"ok": True}

    return r


# ---------------------------------------------------------------- schedules

def schedule_routes(team: Team) -> APIRouter:
    r = APIRouter(prefix="/api/schedules")

    def public(s: dict) -> dict:
        out = team.schedules.public(s)
        if s["source"]["type"] == "connection":
            c = team.db.one("SELECT name FROM connections WHERE id=?", s["source"]["connection_id"])
            out["source"] = {**s["source"], "name": c["name"] if c else ""}
        return out

    def what_to_scan(source, who: Identity) -> dict:
        """The source of a schedule, checked for this person."""
        if not isinstance(source, dict):
            raise Problem("Choose what to scan", field="source")
        if source.get("type") == "connection":
            return {"type": "connection", "connection_id": team.connections.get(source.get("connection_id"))["id"]}
        folder = str(source.get("folder") or "").strip()
        if not folder:
            raise Problem("Enter a folder", field="folder")
        folder = os.path.abspath(os.path.expanduser(folder))
        team.check_folder(Path(folder), who)
        return {"type": "folder", "folder": folder}

    @r.get("")
    def show_all():
        return [public(s) for s in team.schedules.list()]

    @r.post("")
    def add(request: Request, body: dict = Body(...)):
        who = request.state.who
        body = {"private": team.settings.get("private", False), **body}
        s = team.schedules.save(body, what_to_scan(body.get("source"), who), by=who.name)
        team.db.log(who, "schedule.added", f"Added the schedule {s['name']} ({in_words(s)})")
        return public(s)

    @r.post("/preview")
    def preview(body: dict = Body(...)):
        s, t, times = clean_timing(body), time.time(), []
        for _ in range(3):
            t = next_run(s, t)
            times.append(iso(t))
        return {"when": in_words(s), "next": times}

    @r.patch("/{schedule_id}")
    def change(schedule_id: int, request: Request, body: dict = Body(...)):
        who, old = request.state.who, team.schedules.get(schedule_id)
        same = body.get("source") is None or body["source"] == old["source"]
        s = team.schedules.save(body, old["source"] if same else what_to_scan(body["source"], who), by=who.name,
                                schedule_id=schedule_id)
        team.db.log(who, "schedule.changed", f"Changed the schedule {s['name']}")
        return public(s)

    @r.delete("/{schedule_id}")
    def remove(schedule_id: int, request: Request):
        s = team.schedules.get(schedule_id)
        team.schedules.remove(schedule_id)
        team.db.log(request.state.who, "schedule.removed", f"Deleted the schedule {s['name']}")
        return {"ok": True}

    @r.post("/{schedule_id}/run")
    def run_now(schedule_id: int):
        team.schedules.run_soon(schedule_id)
        team.scheduler.look_now()
        return {"queued": True}

    @r.get("/{schedule_id}/history")
    def history(schedule_id: int):
        team.schedules.get(schedule_id)
        return team.schedules.history(schedule_id)

    return r


def _who(u: dict) -> Identity:
    return Identity(name=u["name"], role=u["role"], email=u["email"], user_id=u["id"])


def _account_id(request: Request) -> int:
    who = request.state.who
    if who.user_id is None:
        raise Problem("There is no account to change: logins are not in use here", status=409)
    return who.user_id
