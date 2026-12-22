"""Small things shared by the team modules."""
from __future__ import annotations

import datetime as dt
import re


class Problem(Exception):
    """Something the person can fix. `detail` is shown to them as it is; `field` names the form box it is about."""

    def __init__(self, detail: str, status: int = 400, field: str = "", retry_after: int = 0):
        super().__init__(detail)
        self.detail, self.status, self.field, self.retry_after = detail, status, field, retry_after

    def to_dict(self) -> dict:
        return {"detail": self.detail, **({"field": self.field} if self.field else {})}


def iso(t: float | None) -> str:
    """Seconds since 1970 -> "2026-12-23T02:30:00Z" ("" for no time)."""
    if not t:
        return ""
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plural(n: int, one: str, many: str = "") -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


# Not a full RFC 5322 check (nothing short is): one @, no spaces or control characters, and no characters that could
# break out of an email header.
EMAIL_RE = re.compile(r"^[^@\s,;:<>\"()\[\]\\\x00-\x1f\x7f]{1,64}@[A-Za-z0-9.-]{1,190}$")


def clean_email(value, field: str = "email") -> str:
    v = str(value or "").strip().lower()
    if not EMAIL_RE.match(v) or ".." in v or v.endswith("."):
        raise Problem(f"'{v}' is not an email address" if v else "Enter an email address", field=field)
    return v


def clean_text(value, field: str, what: str, max_len: int = 120, required: bool = True) -> str:
    """One line of text from a form. `what` completes "Enter ..."."""
    v = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
    v = re.sub(r"[\x00-\x1f\x7f]", "", v)
    if required and not v:
        raise Problem(f"Enter {what}", field=field)
    if len(v) > max_len:
        raise Problem(f"Too long: at most {max_len} characters", field=field)
    return v


def clean_id(value, field: str, what: str) -> str:
    """A tenant or client ID: a GUID, or a domain name for the tenant. It becomes part of an address, so nothing else."""
    v = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{2,100}", v):
        raise Problem(f"Enter {what} from Entra", field=field)
    return v


def as_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)
