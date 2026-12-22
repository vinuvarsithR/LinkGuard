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


# ---------------------------------------------------------------- the web app, for the team tests

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

GOOD = "three blue kettles"         # a password


@pytest.fixture
def site(tmp_path, monkeypatch):
    """server.app with an empty workspace of its own. site() gives a new browser; site.team is the Team object."""
    import server
    team = server.team
    for name in ("WORK", "RUNS", "UPLOADS"):
        monkeypatch.setattr(server, name, tmp_path / {"WORK": "", "RUNS": "runs", "UPLOADS": "uploads"}[name])
    monkeypatch.setattr(server, "runs", {})
    monkeypatch.setattr(server, "_linkdb", None)
    monkeypatch.setattr(server, "_stores", {})
    monkeypatch.setattr(team, "work", tmp_path)
    monkeypatch.setattr(team, "_store", None)
    monkeypatch.setattr(team, "shared", False)
    monkeypatch.setitem(server.SETTINGS, "api_key", "")
    monkeypatch.setitem(server.SETTINGS, "use_models", False)
    server.RUNS.mkdir()
    server.UPLOADS.mkdir()

    class Site:
        def __init__(self):
            self.team = team

        def __call__(self) -> TestClient:
            return TestClient(server.app, base_url="http://localhost:8000")

        def admin(self) -> TestClient:
            c = self()
            assert c.post("/api/first-admin", json={"name": "Asha Rao", "email": "asha@acme.com",
                                                    "password": GOOD}).status_code == 200
            return c

        def person(self, admin: TestClient, role: str, email: str = "") -> TestClient:
            email = email or f"{role}@acme.com"
            r = admin.post("/api/users", json={"name": role.title(), "email": email, "role": role})
            assert r.status_code == 200, r.text
            c = self()
            token = r.json()["link"].split("invite=")[1]
            assert c.post(f"/api/invite/{token}", json={"password": GOOD}).status_code == 200
            return c
    yield Site()
    if team._store is not None:
        team._store.close()
