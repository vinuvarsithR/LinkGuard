"""Microsoft Graph, called as an app (no person signs in): used for SharePoint and for sending mail from Microsoft 365.

The administrator registers an app in Microsoft Entra and gives LinkGuard its tenant ID, client ID and client secret;
README, "Connect SharePoint", has the steps.
"""
from __future__ import annotations

import random
import re
import threading
import time

import httpx

from .common import Problem

LOGIN = "https://login.microsoftonline.com"
GRAPH = "https://graph.microsoft.com/v1.0"
TRIES = 6
LONGEST_WAIT = 300        # seconds; Graph normally asks for 10 to 120

# error numbers of the sign-in service that have one clear meaning
SIGN_IN = {
    "AADSTS7000215": ("The client secret is not right. Copy the secret's Value from Entra, not its Secret ID.", "client_secret"),
    "AADSTS7000222": ("The client secret has expired. Make a new one in Entra (Certificates & secrets).", "client_secret"),
    "AADSTS700016": ("There is no app with this client ID in this organisation.", "client_id"),
    "AADSTS90002": ("There is no organisation with this tenant ID.", "tenant_id"),
    "AADSTS900023": ("That is not a tenant ID.", "tenant_id"),
}


class Graph:
    def __init__(self, tenant_id: str, client_id: str, client_secret: str):
        self.tenant, self.client, self.secret = tenant_id, client_id, client_secret
        self._http = httpx.Client(timeout=httpx.Timeout(60.0, connect=15.0), follow_redirects=False)
        self._token, self._token_until = "", 0.0
        self._lock = threading.Lock()
        self._resume_at = 0.0                # Graph asked everybody to wait until then

    def close(self):
        self._http.close()

    # ------------------------------------------------------------ signing in
    def token(self, fresh: bool = False) -> str:
        with self._lock:
            if fresh or time.monotonic() > self._token_until:
                try:
                    r = self._http.post(f"{LOGIN}/{self.tenant}/oauth2/v2.0/token", data={
                        "grant_type": "client_credentials", "client_id": self.client, "client_secret": self.secret,
                        "scope": "https://graph.microsoft.com/.default"})
                except httpx.HTTPError as e:
                    raise Problem(f"Microsoft's sign-in service could not be reached ({type(e).__name__}). "
                                  "Is this server allowed to open login.microsoftonline.com?", status=502)
                body = _json(r)
                if r.status_code != 200 or not body.get("access_token"):
                    raise self._refused(body, r.status_code)
                self._token = body["access_token"]
                self._token_until = time.monotonic() + max(60, int(body.get("expires_in") or 3600) - 300)
            return self._token

    @staticmethod
    def _refused(body: dict, status: int) -> Problem:
        text = str(body.get("error_description") or body.get("error") or f"error {status}")
        code = re.search(r"AADSTS\d+", text)
        if code and code[0] in SIGN_IN:
            detail, field = SIGN_IN[code[0]]
            return Problem(detail, status=502, field=field)
        return Problem("Microsoft refused the sign-in: " + text.splitlines()[0][:300], status=502)

    # ------------------------------------------------------------ calls
    def call(self, method: str, url: str, headers: dict | None = None, **kw) -> httpx.Response:
        """One Graph request; `url` is a path or a full address that Graph itself handed out (next page).
        Waits when Graph says it is busy. Any other answer, good or bad, is returned to the caller."""
        if url.startswith("/"):
            url = GRAPH + url
        if not url.startswith(GRAPH + "/"):
            raise Problem("Microsoft Graph pointed to an unexpected address", status=502)   # never send our token there
        lost = None
        for attempt in range(TRIES):
            time.sleep(max(0.0, self._resume_at - time.monotonic()))
            try:
                r = self._http.request(method, url, **kw, headers={
                    **(headers or {}), "Authorization": f"Bearer {self.token(fresh=attempt == 1 and lost == 401)}"})
            except httpx.TransportError as e:
                lost = e
                if method not in ("GET", "HEAD"):
                    break                     # it may have been done already: doing it twice could be wrong
                self._pause(None, attempt)
                continue
            if r.status_code == 401 and attempt == 0:
                lost = 401                    # the token may just have been withdrawn: get a new one, once
                continue
            if r.status_code in (429, 502, 503, 504):
                lost = r.status_code
                if method not in ("GET", "HEAD") and r.status_code in (502, 504):
                    return r
                self._pause(r.headers.get("retry-after"), attempt)
                continue
            return r
        why = "is busy" if lost in (429, 503) else "could not be reached"
        raise Problem(f"Microsoft Graph {why}. Try again later.", status=502)

    def _pause(self, retry_after: str | None, attempt: int):
        """Graph counts all requests of an app together, so when it says "wait", every thread here waits."""
        try:
            seconds = float(retry_after or "")
        except ValueError:
            seconds = 2.0 ** attempt + random.random()
        self._resume_at = max(self._resume_at, time.monotonic() + min(seconds, LONGEST_WAIT))

    def get(self, url: str, **params) -> dict:
        """GET that must succeed; the JSON answer."""
        r = self.call("GET", url, params=params or None)
        if r.status_code != 200:
            raise refusal(r)
        return _json(r)


def _json(r: httpx.Response) -> dict:
    try:
        body = r.json()
        return body if isinstance(body, dict) else {}
    except ValueError:
        return {}


def error_of(r: httpx.Response) -> tuple[str, str]:
    """(code, message) of a Graph error answer."""
    e = _json(r).get("error")
    return (str(e.get("code") or ""), str(e.get("message") or "")) if isinstance(e, dict) else ("", "")


def refusal(r: httpx.Response) -> Problem:
    code, message = error_of(r)
    return Problem(f"Microsoft answered {r.status_code} {code}: {message[:300]}".rstrip(": "), status=502)
