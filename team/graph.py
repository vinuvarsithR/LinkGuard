"""Microsoft Graph, called as an app (no person signs in): used for SharePoint and for sending mail from Microsoft 365.

The administrator registers an app in Microsoft Entra and gives LinkGuard its tenant ID, client ID and client secret;
TEAM.md, "Connect SharePoint", has the steps.
"""
from __future__ import annotations

import re

from .common import Problem
from .web import Api, json_of

LOGIN = "https://login.microsoftonline.com"
GRAPH = "https://graph.microsoft.com/v1.0"

# error numbers of the sign-in service that have one clear meaning
SIGN_IN = {
    "AADSTS7000215": ("The client secret is not right. Copy the secret's Value from Entra, not its Secret ID.", "client_secret"),
    "AADSTS7000222": ("The client secret has expired. Make a new one in Entra (Certificates & secrets).", "client_secret"),
    "AADSTS700016": ("There is no app with this client ID in this organisation.", "client_id"),
    "AADSTS90002": ("There is no organisation with this tenant ID.", "tenant_id"),
    "AADSTS900023": ("That is not a tenant ID.", "tenant_id"),
}


class Graph(Api):
    name = "Microsoft"

    def __init__(self, tenant_id: str, client_id: str, client_secret: str):
        super().__init__()
        self.tenant, self.client, self.secret = tenant_id, client_id, client_secret
        self.homes = (GRAPH + "/",)

    def sign_in(self) -> tuple[str, float]:
        r = self.post_sign_in(f"{LOGIN}/{self.tenant}/oauth2/v2.0/token", grant_type="client_credentials",
                              client_id=self.client, client_secret=self.secret,
                              scope="https://graph.microsoft.com/.default")
        body = json_of(r)
        if r.status_code == 200 and body.get("access_token"):
            return body["access_token"], float(body.get("expires_in") or 3600)
        text = str(body.get("error_description") or body.get("error") or f"error {r.status_code}")
        code = re.search(r"AADSTS\d+", text)
        if code and code[0] in SIGN_IN:
            detail, field = SIGN_IN[code[0]]
            raise Problem(detail, status=502, field=field)
        raise Problem("Microsoft refused the sign-in: " + text.splitlines()[0][:300], status=502)

    def call(self, method: str, url: str, headers: dict | None = None, **kw):
        """url may be a path below /v1.0."""
        return super().call(method, GRAPH + url if url.startswith("/") else url, headers, **kw)
