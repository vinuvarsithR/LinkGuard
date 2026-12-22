"""Calling an online service politely: sign in, wait when it says it is busy, try again when the connection drops."""
from __future__ import annotations

import random
import threading
import time
from pathlib import Path

import httpx

from .common import Problem

TRIES = 6
LONGEST_WAIT = 300        # seconds; services normally ask for 10 to 120


class Unreachable(Problem):
    """The whole service can't be used right now (down, busy, or it does not let LinkGuard in), so there is no point in
    trying the next document."""


class Api:
    name = ""                                # for messages
    homes: tuple[str, ...] = ()              # the only addresses our token is ever sent to

    def __init__(self):
        self.http = httpx.Client(timeout=httpx.Timeout(60.0, connect=15.0), follow_redirects=False)
        self._token, self._token_until = "", 0.0
        self._lock = threading.Lock()
        self._resume_at = 0.0                # the service asked everybody to wait until then

    def close(self):
        self.http.close()

    def sign_in(self) -> tuple[str, float]:
        """A new token, and for how many seconds it is good."""
        raise NotImplementedError

    def is_busy(self, r: httpx.Response) -> bool:
        return r.status_code in (429, 500, 502, 503, 504)

    def token(self, fresh: bool = False) -> str:
        with self._lock:
            if fresh or time.monotonic() > self._token_until:
                try:
                    self._token, seconds = self.sign_in()
                except Problem as e:
                    raise Unreachable(e.detail, status=e.status, field=e.field)
                self._token_until = time.monotonic() + max(60.0, seconds - 300)
            return self._token

    def post_sign_in(self, url: str, **form) -> httpx.Response:
        try:
            return self.http.post(url, data=form)
        except httpx.HTTPError as e:
            raise Problem(f"{self.name}'s sign-in service could not be reached ({type(e).__name__}). "
                          f"Is this computer allowed to open {httpx.URL(url).host}?", status=502)

    def call(self, method: str, url: str, headers: dict | None = None, **kw) -> httpx.Response:
        """One signed-in request. `url` is a full address, also one the service itself handed out (the next page).
        Waits while the service is busy. Any other answer, good or bad, is returned to the caller."""
        if not url.startswith(self.homes):
            raise Problem(f"{self.name} pointed to an unexpected address", status=502)      # never send our token there
        reading = method == "GET"
        fresh, lost = False, ""
        for attempt in range(TRIES):
            time.sleep(max(0.0, self._resume_at - time.monotonic()))
            try:
                r = self.http.request(method, url, **kw, headers={
                    **(headers or {}), "Authorization": f"Bearer {self.token(fresh)}"})
            except httpx.TransportError as e:
                lost = "could not be reached"
                if not reading and not isinstance(e, httpx.ConnectError):
                    break                     # it may have been done already: doing it twice could be wrong
                self._pause("", attempt)
                continue
            if r.status_code == 401 and not fresh:
                fresh = True                  # the token may just have been withdrawn: get a new one, once
                continue
            fresh = False
            if self.is_busy(r) and (reading or r.status_code in (403, 429, 503)):
                lost = "is busy"
                self._pause(r.headers.get("retry-after", ""), attempt)
                continue
            return r
        raise Unreachable(f"{self.name} {lost or 'does not accept the sign-in'}. Try again later.", status=502)

    def _pause(self, retry_after: str, attempt: int):
        """Services count all requests of an app together, so when one is told to wait, every thread here waits."""
        try:
            seconds = float(retry_after)
        except ValueError:
            seconds = 2.0 ** attempt + random.random()
        self._resume_at = max(self._resume_at, time.monotonic() + min(seconds, LONGEST_WAIT))

    def get(self, url: str, **params) -> dict:
        """A GET that must succeed; the JSON answer."""
        r = self.call("GET", url, params=params or None)
        if r.status_code != 200:
            raise self.refusal(r)
        return json_of(r)

    def refusal(self, r: httpx.Response) -> Problem:
        code, message = error_of(r)
        return Problem(f"{self.name} answered {r.status_code} {code}: {message[:300]}".rstrip(": "), status=502)

    def save(self, url: str, to: Path, signed_in: bool = False, limit: int = 0) -> int:
        """Stream a file to disk; the number of bytes. A cut-off download raises, it never leaves half a file as good."""
        for attempt in range(3):
            headers = {"Authorization": f"Bearer {self.token()}"} if signed_in else {}
            if signed_in and not url.startswith(self.homes):
                raise Problem(f"{self.name} pointed to an unexpected address", status=502)
            time.sleep(max(0.0, self._resume_at - time.monotonic()))
            try:
                with self.http.stream("GET", url, headers=headers) as r:
                    if r.status_code != 200:
                        r.read()
                        if not self.is_busy(r):
                            raise self.refusal(r)
                        self._pause(r.headers.get("retry-after", ""), attempt)
                        continue
                    size = 0
                    with open(to, "wb") as f:
                        for chunk in r.iter_bytes(1 << 20):
                            size += len(chunk)
                            if limit and size > limit:
                                raise Problem(f"It is larger than {limit // 1_000_000} MB")
                            f.write(chunk)
                    return size
            except httpx.TransportError:
                self._pause("", attempt)
        raise Unreachable(f"{self.name} could not be reached. Try again later.", status=502)


def json_of(r: httpx.Response) -> dict:
    try:
        body = r.json()
        return body if isinstance(body, dict) else {}
    except ValueError:
        return {}


def error_of(r: httpx.Response) -> tuple[str, str]:
    """(code, message) of an error answer; Microsoft and Google use the same envelope."""
    e = json_of(r).get("error")
    if not isinstance(e, dict):
        return "", str(e or "")
    first = (e.get("errors") or [{}])[0]
    return str(first.get("reason") or e.get("code") or ""), str(e.get("message") or "")
