"""People, passwords, sign-in and invite links.

- Nobody ever types a password for someone else: an admin creates a one-time link and the person chooses their own.
- The database only holds hashes: of passwords (scrypt), and of session cookies and links (SHA-256), so a copy of it does
  not let anyone sign in.
- Guessing is slowed down per email + address and per address; the wait is reported, not hidden.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

from . import passwords
from .common import Problem, clean_email, clean_text, iso
from .store import Store

ROLES = ("viewer", "reviewer", "admin")

IDLE_HOURS = 12                  # signed out after this long without using LinkGuard
SESSION_DAYS = 7                 # and at the latest after this long
LINK_HOURS = {"invite": 7 * 24, "reset": 24}

WINDOW = 15 * 60                 # guesses are counted over the last 15 minutes
LIMITS = {                       # kind -> (per who + address, per address, per who)
    "login": (5, 30, 50),
    "code": (10, 10, 50),
    "forgot": (3, 10, 5),
}


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_setup_code() -> str:
    """Printed in the server's console; whoever can read it may create the first admin."""
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"       # no 0/O or 1/I
    raw = "".join(secrets.choice(letters) for _ in range(12))
    return "-".join(raw[i:i + 4] for i in range(0, 12, 4))


class Accounts:
    def __init__(self, store: Store, session_hours: float = IDLE_HOURS):
        self.db = store
        self.idle = float(session_hours) * 3600

    # ------------------------------------------------------------ people
    def any(self) -> bool:
        return self.db.one("SELECT 1 AS x FROM users LIMIT 1") is not None

    def get(self, user_id: int) -> dict:
        u = self.db.one("SELECT * FROM users WHERE id=?", user_id)
        if not u:
            raise Problem("That person is not in the list any more", status=404)
        return u

    def by_email(self, email: str) -> dict | None:
        return self.db.one("SELECT * FROM users WHERE email=?", email.strip().lower())

    def list(self) -> list[dict]:
        return self.db.all("SELECT * FROM users ORDER BY name COLLATE NOCASE, id")

    @staticmethod
    def public(u: dict, you: int | None = None) -> dict:
        """What the browser may see of a person (never the hash)."""
        return {"id": u["id"], "name": u["name"], "email": u["email"], "role": u["role"],
                "status": "disabled" if u["disabled"] else "active" if u["password"] else "invited",
                "created_at": iso(u["created_at"]), "last_login_at": iso(u["last_login_at"]), "you": u["id"] == you}

    def _insert(self, name: str, email: str, role: str, password_hash: str = "") -> dict:
        if role not in ROLES:
            raise Problem("Choose a role: viewer, reviewer or admin", field="role")
        if self.by_email(email):
            raise Problem(f"{email} already has an account", status=409, field="email")
        cur = self.db.run("INSERT INTO users(email, name, role, password, created_at) VALUES (?,?,?,?,?)",
                          email, name, role, password_hash, time.time())
        return self.get(cur.lastrowid)

    def create_first_admin(self, name, email, password) -> dict:
        name, email = clean_text(name, "name", "your name"), clean_email(email)
        bad = passwords.problem_with(password, name, email)
        if bad:
            raise Problem(bad, field="password")
        hashed = passwords.hash_password(password)
        with self.db.tx():
            if self.any():
                raise Problem("There is already an account here. Sign in instead.", status=409)
            return self._insert(name, email, "admin", hashed)

    def add(self, name, email, role) -> tuple[dict, str, float]:
        """New person + the token of their invite link."""
        with self.db.tx():
            u = self._insert(clean_text(name, "name", "a name"), clean_email(email), str(role or ""))
            token, until = self.new_link(u["id"])
        return u, token, until

    def update(self, user_id: int, name=None, role=None, disabled=None) -> dict:
        with self.db.tx():
            u = self.get(user_id)
            if name is not None:
                u["name"] = clean_text(name, "name", "a name")
            if role is not None:
                if role not in ROLES:
                    raise Problem("Choose a role: viewer, reviewer or admin", field="role")
                u["role"] = role
            if disabled is not None:
                u["disabled"] = int(bool(disabled))
            if u["role"] != "admin" or u["disabled"]:
                self._keep_an_admin(user_id)
            self.db.run("UPDATE users SET name=?, role=?, disabled=? WHERE id=?",
                        u["name"], u["role"], u["disabled"], user_id)
            if u["disabled"]:
                self.sign_out_everywhere(user_id)
                self.db.run("DELETE FROM links WHERE user_id=?", user_id)
        return self.get(user_id)

    def remove(self, user_id: int):
        with self.db.tx():
            self.get(user_id)
            self._keep_an_admin(user_id)
            self.db.run("DELETE FROM users WHERE id=?", user_id)      # sessions and links go with it

    def _keep_an_admin(self, leaving: int):
        """Refuse a change that would leave nobody able to manage LinkGuard."""
        left = self.db.one("SELECT COUNT(*) AS n FROM users WHERE role='admin' AND disabled=0 AND password<>'' AND id<>?",
                           leaving)["n"]
        was = self.db.one("SELECT role, disabled, password FROM users WHERE id=?", leaving)
        if left == 0 and was["role"] == "admin" and not was["disabled"] and was["password"]:
            raise Problem("This is the only admin. Make someone else an admin first.", status=409)

    # ------------------------------------------------------------ one-time links
    def new_link(self, user_id: int) -> tuple[str, float]:
        """Invite (no password yet) or reset link. Any earlier link of this person stops working."""
        u = self.get(user_id)
        if u["disabled"]:
            raise Problem(f"{u['name']}'s account is switched off. Switch it on first.", status=409)
        purpose = "reset" if u["password"] else "invite"
        token, until = secrets.token_urlsafe(32), time.time() + LINK_HOURS[purpose] * 3600
        with self.db.tx():
            self.db.run("DELETE FROM links WHERE user_id=? OR expires_at<?", user_id, time.time())
            self.db.run("INSERT INTO links(token, user_id, purpose, expires_at) VALUES (?,?,?,?)",
                        _digest(token), user_id, purpose, until)
        return token, until

    def open_link(self, token: str) -> dict:
        r = self.db.one("SELECT l.purpose, u.* FROM links l JOIN users u ON u.id = l.user_id "
                        "WHERE l.token=? AND l.expires_at>? AND u.disabled=0", _digest(token), time.time())
        if not r:
            raise Problem("This link has been used already or is too old. Ask an admin for a new one.", status=404)
        return r

    def use_link(self, token: str, password) -> dict:
        r = self.open_link(token)
        bad = passwords.problem_with(password, r["name"], r["email"])
        if bad:
            raise Problem(bad, field="password")
        hashed = passwords.hash_password(password)
        with self.db.tx():
            r = self.open_link(token)             # still valid? (two clicks at the same moment)
            self.db.run("DELETE FROM links WHERE user_id=?", r["id"])
            self.db.run("UPDATE users SET password=? WHERE id=?", hashed, r["id"])
            self.sign_out_everywhere(r["id"])     # whoever knew the old password is out
            self.db.run("DELETE FROM attempts WHERE kind='login' AND who=?", r["email"])
        return dict(self.get(r["id"]), purpose=r["purpose"])

    # ------------------------------------------------------------ slowing down guesses
    def _count(self, kind: str, extra: str, *args) -> tuple[int, float]:
        r = self.db.one(f"SELECT COUNT(*) AS n, MIN(at) AS first FROM attempts WHERE kind=? AND at>? {extra}",
                        kind, time.time() - WINDOW, *args)
        return r["n"], r["first"] or 0.0

    def check_rate(self, kind: str, who: str, ip: str):
        pair, per_ip, per_who = LIMITS[kind]
        for limit, (n, first) in ((pair, self._count(kind, "AND who=? AND ip=?", who, ip)),
                                  (per_ip, self._count(kind, "AND ip=?", ip)),
                                  (per_who, self._count(kind, "AND who=?", who))):
            if n >= limit:
                wait = max(1, int(first + WINDOW - time.time()))
                raise Problem(f"Too many tries. Wait {(wait + 59) // 60} min and try again.", status=429,
                              retry_after=wait)

    def note_attempt(self, kind: str, who: str, ip: str):
        self.db.run("DELETE FROM attempts WHERE at<?", time.time() - WINDOW)
        self.db.run("INSERT INTO attempts(kind, who, ip, at) VALUES (?,?,?,?)", kind, who[:254], ip, time.time())

    # ------------------------------------------------------------ signing in
    def sign_in(self, email, password, ip: str) -> dict:
        who = str(email or "").strip().lower()[:254]
        self.check_rate("login", who, ip)
        # counted before the slow check, so that many guesses sent at the same moment are all counted
        self.note_attempt("login", who, ip)
        u = self.by_email(who)
        ok = passwords.check_password(str(password or "")[:passwords.MAX_LENGTH],
                                      (u or {}).get("password") or passwords.DUMMY)
        if not (u and u["password"] and ok) or u["disabled"]:
            raise Problem("Email or password is wrong", status=401)
        self.db.run("DELETE FROM attempts WHERE kind='login' AND who=? AND ip=?", who, ip)
        if passwords.outdated(u["password"]):
            self.db.run("UPDATE users SET password=? WHERE id=?", passwords.hash_password(password), u["id"])
        return u

    def start_session(self, user_id: int) -> str:
        token, now = secrets.token_urlsafe(32), time.time()
        with self.db.tx():
            self.db.run("DELETE FROM sessions WHERE expires_at<? OR seen_at<?", now, now - self.idle)
            self.db.run("INSERT INTO sessions(token, user_id, created_at, seen_at, expires_at) VALUES (?,?,?,?,?)",
                        _digest(token), user_id, now, now, now + SESSION_DAYS * 86400)
            self.db.run("UPDATE users SET last_login_at=? WHERE id=?", now, user_id)
        return token

    def session_user(self, token: str) -> dict | None:
        """The person behind a session cookie, or None. Role and disabled are read fresh on every request."""
        if not token:
            return None
        now, d = time.time(), _digest(token)
        r = self.db.one("SELECT s.seen_at, u.* FROM sessions s JOIN users u ON u.id = s.user_id "
                        "WHERE s.token=? AND s.expires_at>? AND s.seen_at>? AND u.disabled=0", d, now, now - self.idle)
        if r and now - r["seen_at"] > 60:         # at most one write a minute per person
            self.db.run("UPDATE sessions SET seen_at=? WHERE token=?", now, d)
        return r

    def sign_out(self, token: str):
        self.db.run("DELETE FROM sessions WHERE token=?", _digest(token or ""))

    def sign_out_everywhere(self, user_id: int, keep: str = ""):
        self.db.run("DELETE FROM sessions WHERE user_id=? AND token<>?", user_id, _digest(keep) if keep else "")

    def change_password(self, user_id: int, current, new, ip: str, keep: str = ""):
        u = self.get(user_id)
        self.check_rate("login", u["email"], ip)
        if not passwords.check_password(str(current or "")[:passwords.MAX_LENGTH], u["password"]):
            self.note_attempt("login", u["email"], ip)
            raise Problem("Your current password is wrong", field="current")
        bad = passwords.problem_with(new, u["name"], u["email"])
        if bad:
            raise Problem(bad, field="new")
        hashed = passwords.hash_password(new)
        with self.db.tx():
            self.db.run("UPDATE users SET password=? WHERE id=?", hashed, user_id)
            self.db.run("DELETE FROM links WHERE user_id=?", user_id)
            self.sign_out_everywhere(user_id, keep=keep)

    def check_code(self, given, expected: str, ip: str):
        """The setup code for the first admin account."""
        self.check_rate("code", "setup", ip)
        g = str(given or "").upper().replace("-", "").replace(" ", "")
        if not expected or not hmac.compare_digest(g.encode("utf-8"), expected.replace("-", "").encode("utf-8")):
            self.note_attempt("code", "setup", ip)
            raise Problem("That is not the setup code shown in LinkGuard's console window", status=403, field="code")
