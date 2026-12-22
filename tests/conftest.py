"""Tests never touch the real workspace (accounts, saved passwords, scans) or the real settings.json."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_tmp = tempfile.mkdtemp(prefix="linkguard-tests-")
os.environ["LINKGUARD_WORKSPACE"] = _tmp
os.environ["LINKGUARD_SETTINGS"] = os.path.join(_tmp, "settings.json")
for _name in ("LINKGUARD_HOST", "LINKGUARD_PORT", "LINKGUARD_API_KEY", "LINKGUARD_PUBLIC_URL", "LINKGUARD_SECRET_KEY"):
    os.environ.pop(_name, None)


# Hashing a password is slow on purpose. The tests sign in many times, so they use a cheap setting
# (test_real_password_hashes_are_slow_ones checks the real one).
from team import passwords  # noqa: E402

REAL_SCRYPT_COST = (passwords.N, passwords.R, passwords.P)
passwords.N, passwords.R, passwords.P = 2 ** 4, 8, 1
passwords.DUMMY = passwords.hash_password("nobody's password")
