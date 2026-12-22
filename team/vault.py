"""Encrypts the passwords and keys LinkGuard has to keep (mail server, SharePoint app, Google robot account).

They cannot be hashed like people's passwords, because LinkGuard needs the real value to sign in somewhere else. So they
are encrypted (Fernet: AES-128-CBC + HMAC-SHA256) with a key that is not in the database: either the environment variable
LINKGUARD_SECRET_KEY, or the file workspace/secret.key, made on first use.

What this protects: a copy or backup of the database alone is useless. What it cannot protect: someone who can read both
the database and the key file on the server.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
from pathlib import Path

from .common import Problem

ENV = "LINKGUARD_SECRET_KEY"


class Vault:
    def __init__(self, folder: Path | str):
        self.key_file = Path(folder) / "secret.key"
        self._fernet = None
        self._lock = threading.Lock()

    def _box(self):
        with self._lock:
            if self._fernet is None:
                from cryptography.fernet import Fernet
                env = os.environ.get(ENV, "").strip()
                if env:
                    # any long random text works: it is turned into a key of the right shape
                    key = base64.urlsafe_b64encode(hashlib.sha256(env.encode("utf-8")).digest())
                elif self.key_file.exists():
                    key = self.key_file.read_bytes().strip()
                else:
                    key = Fernet.generate_key()
                    self.key_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    # created readable by this account only; O_EXCL: never overwrite a key another process just made
                    fd = os.open(self.key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        f.write(key)
                self._fernet = Fernet(key)
            return self._fernet

    def seal(self, data: dict) -> str:
        return self._box().encrypt(json.dumps(data).encode("utf-8")).decode("ascii")

    def open(self, sealed: str) -> dict:
        if not sealed:
            return {}
        from cryptography.fernet import InvalidToken
        try:
            return json.loads(self._box().decrypt(sealed.encode("ascii")))
        except InvalidToken:
            raise Problem("The saved password or key can't be read any more, because LinkGuard's own key has changed "
                          f"({ENV} or {self.key_file.name}). Enter it again.", status=409)
