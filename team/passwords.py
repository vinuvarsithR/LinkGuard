"""Password hashing with scrypt from Python's standard library.

N=2^15, r=8, p=3 (32 MiB per guess) is one of the equal-strength settings in OWASP's Password Storage Cheat Sheet.
The settings are stored with each hash, so they can be raised later without locking anyone out.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import unicodedata

N, R, P = 2 ** 15, 8, 3
MIN_LENGTH, MAX_LENGTH = 12, 256

# long enough to pass the length rule, and among the first things anyone would try
COMMON = {"password1234", "passwordpassword", "123456789012", "1234567890123", "qwertyuiopas", "qwertyuiop123",
          "linkguard1234", "linkguardadmin", "administrator", "administrator1", "changeme1234", "welcome12345",
          "letmein12345", "iloveyou1234", "adminadminadmin", "passw0rd1234", "abcdefghijkl", "abcd12345678"}

_slots = threading.Semaphore(4)      # at most 4 hashes (4 x 32 MiB) at a time, however many people sign in


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    data = unicodedata.normalize("NFKC", password).encode("utf-8")
    with _slots:
        return hashlib.scrypt(data, salt=salt, n=n, r=r, p=p, maxmem=256 * n * r, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = _scrypt(password, salt, N, R, P)
    return "$".join(["scrypt", str(N), str(R), str(P), base64.b64encode(salt).decode(), base64.b64encode(h).decode()])


def check_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, h = stored.split("$")
        if kind != "scrypt":
            return False
        got = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(got, base64.b64decode(h))
    except ValueError:
        return False


def outdated(stored: str) -> bool:
    return not stored.startswith(f"scrypt${N}${R}${P}$")


def problem_with(password, name: str = "", email: str = "") -> str:
    """Why this password cannot be used, as a sentence for the person ('' = it is fine)."""
    if not isinstance(password, str) or len(password) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters. A few random words work well."
    if len(password) > MAX_LENGTH:
        return f"Use at most {MAX_LENGTH} characters."
    p = password.lower()
    if p in COMMON or len(set(p)) < 4 or p.replace(" ", "") in {name.lower().replace(" ", ""), email.lower()}:
        return "That password is too easy to guess. A few random words work well."
    return ""


# Checked when the email is unknown, so that a wrong email takes as long to refuse as a wrong password.
DUMMY = hash_password(secrets.token_urlsafe(16))
