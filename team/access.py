"""Who is calling, and may they?  One place, checked for every /api/ request before the route runs.

Two situations:
- One person on their own computer (the normal `start.bat`): the server only listens on localhost and nobody has made an
  account. There is no login and that person may do everything, exactly as before.
- A team: as soon as the server listens on the network, or has a public_url or an api_key in settings.json, or the first
  account exists, every request needs a signed-in person whose role allows it.

A route that nobody thought about is still protected: reading needs a viewer, changing anything needs a reviewer.
"""
from __future__ import annotations

import getpass
import hmac
import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse

from pipeline.netconfig import is_shared_host

COOKIE = "lg_session"

VIEW, SCAN, APPROVE, SCHEDULE, MANAGE = "view", "scan", "approve", "schedule", "manage"
ALL = frozenset({VIEW, SCAN, APPROVE, SCHEDULE, MANAGE})
MAY = {
    "viewer": frozenset({VIEW}),
    "reviewer": frozenset({VIEW, SCAN, APPROVE, SCHEDULE}),
    "admin": ALL,
    "owner": ALL,                         # the person at their own computer, no login
    "key": frozenset({VIEW, SCAN}),       # the api_key from settings.json, for scripts: it is nobody in particular
}

OPEN = None                               # no sign-in needed
RULES = [                                 # first match wins
    ("*", r"/api/(session|login|logout|first-admin|forgot-password)", OPEN),
    ("*", r"/api/invite/[^/]+", OPEN),
    ("*", r"/api/me(/password)?", VIEW),
    ("*", r"/api/(users|email|activity)(/.*)?", MANAGE),
    ("GET", r"/api/connections", SCAN),
    ("*", r"/api/connections(/.*)?", MANAGE),
    ("GET", r"/api/schedules(/.*)?", VIEW),
    ("*", r"/api/schedules(/.*)?", SCHEDULE),
    ("*", r"/api/(run|upload)", SCAN),
    ("GET", r"/.*", VIEW),
    ("*", r"/.*", APPROVE),
]
RULES = [(m, re.compile(p), need) for m, p, need in RULES]
ODD = re.compile(r"[\x00-\x1f\x7f]")      # no real address has control characters in it

HEADERS = {
    "X-Frame-Options": "DENY",            # no other website can show LinkGuard inside its own page to steal clicks
    "Referrer-Policy": "same-origin",     # a website opened from a report does not learn where it was opened from
}

REFUSED = {
    SCAN: "Your role can read reports but not start scans. Ask an admin to make you a reviewer.",
    APPROVE: "Your role can read reports but not approve or change anything. Ask an admin to make you a reviewer.",
    SCHEDULE: "Your role can see schedules but not change them. Ask an admin to make you a reviewer.",
    MANAGE: "Only an admin can do this.",
}


@dataclass(frozen=True)
class Identity:
    name: str
    role: str
    email: str = ""
    user_id: int | None = None

    def may(self, need: str) -> bool:
        return need in MAY.get(self.role, ())

    @property
    def label(self) -> str:
        """How this person is written into change logs."""
        return f"{self.name} <{self.email}>" if self.email else self.name

    def can(self) -> dict:
        return {k: self.may(k) for k in (SCAN, APPROVE, SCHEDULE, MANAGE)}


def owner() -> Identity:
    try:
        name = getpass.getuser()
    except Exception:            # no user name in some containers
        name = "Owner"
    return Identity(name=name, role="owner")


def need_for(method: str, path: str) -> str | None:
    method = "GET" if method == "HEAD" else method
    for m, pattern, need in RULES:
        if m in ("*", method) and pattern.fullmatch(path):
            return need
    return MANAGE


def others_can_reach(settings: dict) -> bool:
    """Does this server serve more than the person at the computer it runs on: directly, or through a web server in
    front of it that answers at public_url?"""
    return (is_shared_host(settings.get("host"))
            or is_shared_host(_host_name(urlsplit(str(settings.get("public_url") or "")).netloc)))


def _host_name(host_header: str) -> str:
    try:
        return (urlsplit("//" + host_header).hostname or "").lower()
    except ValueError:
        return ""


def _is_plain_name_or_ip(host: str) -> bool:
    if "." not in host or host.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


FORWARDED = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip")


def _not_from_this_computer(request: Request) -> bool:
    """Without a login only the person at this computer may talk to LinkGuard. Two ways others could get in:
    - A web page points its own name at 127.0.0.1 ("DNS rebinding") and reads everything; its name is in the Host header.
    - Somebody puts a web server in front of LinkGuard, which then reaches it from this computer for the whole network.
      Many add headers that say so, and the browser names the address it really used in Origin or Referer."""
    names = [_host_name(request.headers.get("host", ""))]
    for h in ("origin", "referer"):
        names.append(_host_name(request.headers.get(h, "").partition("//")[2].split("/")[0]))
    return any(h in request.headers for h in FORWARDED) or not all(_is_plain_name_or_ip(n) for n in names)


class Gate:
    """The middleware. `team` gives it the settings and the accounts."""

    def __init__(self, team):
        self.team = team

    def login_required(self) -> bool:
        t = self.team
        return t.shared or bool(t.settings.get("api_key")) or t.accounts.any()

    def identify(self, request: Request) -> Identity | None:
        if not self.login_required():
            return owner()
        u = self.team.accounts.session_user(request.cookies.get(COOKIE, ""))
        if u:
            return Identity(name=u["name"], role=u["role"], email=u["email"], user_id=u["id"])
        key, given = str(self.team.settings.get("api_key") or ""), request.headers.get("x-api-key") or ""
        if key and given and hmac.compare_digest(given.encode("utf-8"), key.encode("utf-8")):
            return Identity(name="Access key", role="key")
        return None

    def _from_elsewhere(self, request: Request) -> bool:
        """True when a web page of another site makes the browser send this request (CSRF)."""
        site = request.headers.get("sec-fetch-site")
        if site:
            return site not in ("same-origin", "none")
        origin = request.headers.get("origin")
        if origin is None:
            return False                 # not a browser: every browser sends Origin when another site posts
        allowed = {request.headers.get("host", "").lower()}
        public = urlsplit(self.team.public_url())
        if public.netloc:
            allowed.add(public.netloc.lower())
        try:
            return urlsplit(origin).netloc.lower() not in allowed
        except ValueError:
            return True

    async def __call__(self, request: Request, call_next):
        response = await self._check(request, call_next)
        for name, value in HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    async def _check(self, request: Request, call_next):
        path = request.scope["path"]     # what the router will match, already decoded
        if ODD.search(path):
            # the router ignores a line break at the end of an address, the rules above would not: refuse it
            return _no(400, "Bad address")
        if not path.startswith("/api/"):
            return await call_next(request)

        if request.method not in ("GET", "HEAD", "OPTIONS") and self._from_elsewhere(request):
            return _no(403, "This request came from another website, so it was refused")
        if not self.login_required() and _not_from_this_computer(request):
            return _no(403, "LinkGuard has no logins yet, so it only answers on the computer it runs on: open "
                            "http://localhost there. To let others in, set public_url in settings.json (see TEAM.md).")

        who = self.identify(request)
        need = need_for(request.method, path)
        if need is not OPEN:
            if who is None:
                return _no(401, "Sign in first")
            if not who.may(need):
                return _no(403, "The access key is for scripts: it can scan and read results. Sign in to do this."
                           if who.role == "key" else REFUSED[need])
        request.state.who = who
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def _no(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status, headers={"Cache-Control": "no-store"})
