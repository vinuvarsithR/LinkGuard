"""The HTTP routes of the team features, and the object that ties them together."""
from __future__ import annotations

import threading
from pathlib import Path

from fastapi import APIRouter, Body, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .access import COOKIE, Gate, Identity
from .accounts import SESSION_DAYS, Accounts, new_setup_code
from .common import Problem, as_bool, iso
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

    # opened on first use, so that importing server.py creates no files
    @property
    def db(self) -> Store:
        with self._lock:
            if self._store is None:
                self._store = Store(self.work / "team.db")
                self.vault = Vault(self.work)
                self._accounts = Accounts(self._store, float(self.settings.get("session_hours") or 12))
            return self._store

    @property
    def accounts(self) -> Accounts:
        self.db
        return self._accounts

    def setup_code(self) -> str:
        """The code that lets someone create the first admin on a server that has no accounts yet."""
        with self._lock:
            if not self._code:
                self._code = new_setup_code()
            return self._code

    def public_url(self) -> str:
        """Address people use to open LinkGuard, for links in emails."""
        return str(self.settings.get("public_url") or "").rstrip("/")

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

    def install(self, app: FastAPI):
        app.middleware("http")(self.gate)
        app.add_exception_handler(Problem, _problem)
        app.add_exception_handler(RequestValidationError, _not_understood)
        app.include_router(account_routes(self))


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
                "email_ready": False}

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
        return {"user": team.accounts.public(u, request.state.who.user_id), "link": f"/?invite={token}",
                "emailed": False, "expires_at": iso(until)}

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


def _who(u: dict) -> Identity:
    return Identity(name=u["name"], role=u["role"], email=u["email"], user_id=u["id"])


def _account_id(request: Request) -> int:
    who = request.state.who
    if who.user_id is None:
        raise Problem("There is no account to change: logins are not in use here", status=409)
    return who.user_id
